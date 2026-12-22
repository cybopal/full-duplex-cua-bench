<?php
// Environment service (env-api v1, see ENV_API.md) of an application image that has PHP but no Python: a
// follower of the database container's service, served by PHP's built-in web server next to the application.
//
//     GET  /status   interface version, service digest, readiness
//     POST /reset    empty the framework cache, wait for the application, issue an API token for the user
//                    named by the reset parameter "token_user"; the token is returned as output "api_token"
//
// The application's data lives in its database, which the database container's service restores before it
// calls this one. A database restored from the seed holds no API token, so one is issued for every reset.
//
// Settings (environment): DUPLEXCUA_SERVICE_TOKEN (required request header X-FDCUA-Token when set),
// DUPLEXCUA_SERVICE_APP_ROOT (default /var/www/html), DUPLEXCUA_SERVICE_APP_PORT (default 8080),
// DUPLEXCUA_SERVICE_API_TOKEN_CLIENT (name of the token client, default "environment personal access"),
// DUPLEXCUA_SERVICE_API_TOKEN_NAME (name of the token, default "environment-check").

const ENV_API = '1';
const LOGIN_PATH = '/login';
const LOGIN_TIMEOUT_S = 120;
const TOKEN_PATTERN = '/^ENV_TOKEN=([A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)$/m';

function setting(string $name, string $default = ''): string
{
    $value = getenv('DUPLEXCUA_SERVICE_' . $name);
    return $value === false || $value === '' ? $default : $value;
}

function send(int $code, array $body): void
{
    http_response_code($code);
    header('Content-Type: application/json');
    echo json_encode($body + ['env_api' => ENV_API]);
}

function digest(): ?string
{
    $text = @file_get_contents(dirname(__DIR__) . '/DIGEST');
    return $text === false ? null : (trim($text) ?: null);
}

// The status of GET LOGIN_PATH on the application's port, 0 when there is no answer. Redirects are not followed.
function login_status(?string $host): int
{
    $context = stream_context_create(['http' => [
        'method' => 'GET', 'follow_location' => 0, 'ignore_errors' => true, 'timeout' => 5,
        'header' => $host ? "Host: $host\r\n" : '']]);
    $http_response_header = [];
    $body = @file_get_contents('http://127.0.0.1:' . setting('APP_PORT', '8080') . LOGIN_PATH, false, $context);
    if ($body === false || !$http_response_header) {
        return 0;
    }
    return preg_match('#^HTTP/\S+ (\d{3})#', $http_response_header[0], $match) ? (int) $match[1] : 0;
}

function app_ready(?string $host = null): bool
{
    return in_array(login_status($host), [200, 302], true);
}

// Run a command; returns [exit status, standard output]. $input is written to its standard input.
function run(array $command, string $input = ''): array
{
    $process = proc_open($command, [0 => ['pipe', 'r'], 1 => ['pipe', 'w'], 2 => ['file', '/dev/null', 'w']], $pipes);
    if (!is_resource($process)) {
        throw new RuntimeException('cannot run ' . $command[0]);
    }
    fwrite($pipes[0], $input);
    fclose($pipes[0]);
    $output = stream_get_contents($pipes[1]);
    fclose($pipes[1]);
    return [proc_close($process), $output];
}

function reset_application(array $params): array
{
    $root = setting('APP_ROOT', '/var/www/html');
    $user = $params['token_user'] ?? '';
    if (!is_string($user) || !preg_match('/^[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+$/', $user)) {
        throw new InvalidArgumentException('the reset needs the parameter token_user (a sign-in address)');
    }
    $public = isset($params['public_url']) ? parse_url($params['public_url']) : null;
    $host = $public && isset($public['host']) ? $public['host'] . (isset($public['port']) ? ':' . $public['port'] : '') : null;

    run(['sh', '-c', 'rm -rf "$1"/storage/framework/cache/data/*', '--', $root]);
    $deadline = microtime(true) + LOGIN_TIMEOUT_S;
    while (!app_ready($host)) {
        if (microtime(true) > $deadline) {
            throw new RuntimeException('the application did not answer ' . LOGIN_PATH . ' within ' . LOGIN_TIMEOUT_S . ' s');
        }
        usleep(300000);
    }
    [$status] = run(['php', "$root/artisan", 'passport:client', '--personal',
                     '--name=' . setting('API_TOKEN_CLIENT', 'environment personal access'), '--provider=users', '-n']);
    if ($status !== 0) {
        throw new RuntimeException('preparing the access token failed');
    }
    $script = '<?php
require ' . var_export("$root/vendor/autoload.php", true) . ';
$app = require ' . var_export("$root/bootstrap/app.php", true) . ';
$app->make(Illuminate\Contracts\Console\Kernel::class)->bootstrap();
\Laravel\Passport\Passport::personalAccessTokensExpireIn(new DateInterval(\'P30Y\'));
$token = \FireflyIII\User::where(\'email\', ' . var_export($user, true) . ')->firstOrFail()->createToken('
        . var_export(setting('API_TOKEN_NAME', 'environment-check'), true) . ')->accessToken;
echo "\nENV_TOKEN=$token\n";
';
    [$status, $output] = run(['php'], $script);
    if ($status !== 0 || preg_match_all(TOKEN_PATTERN, $output, $matches) !== 1) {
        throw new RuntimeException('could not issue an access token');
    }
    return ['api_token' => $matches[1][0]];
}

set_time_limit(0);
$token = setting('TOKEN');
if ($token !== '' && !hash_equals($token, $_SERVER['HTTP_X_FDCUA_TOKEN'] ?? '')) {
    send(403, ['error' => 'bad token']);
    return;
}
$route = $_SERVER['REQUEST_METHOD'] . ' ' . parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
if ($route === 'GET /status') {
    send(200, ['service_digest' => digest(), 'ready' => app_ready(), 'running' => true, 'seed' => null,
               'hook' => 'firefly_web', 'routes' => []]);
} elseif ($route === 'POST /reset') {
    $began = microtime(true);
    try {
        $text = file_get_contents('php://input');
        $body = $text === '' ? [] : json_decode($text, true);
        if (!is_array($body) || !is_array($body['params'] ?? [])) {
            send(400, ['error' => 'the request body must be {"params": {...}}']);
            return;
        }
        $outputs = reset_application($body['params'] ?? []);
        send(200, ['reset_s' => round(microtime(true) - $began, 2), 'outputs' => $outputs]);
    } catch (Throwable $error) {  // reported to the caller: a failed reset must not look like a reset
        send(500, ['error' => get_class($error) . ': ' . $error->getMessage()]);
    }
} else {
    send(404, ['error' => 'not found']);
}
