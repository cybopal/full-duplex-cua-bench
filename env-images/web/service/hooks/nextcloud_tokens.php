<?php
// Issue an app password for each account named on standard input ({"name": ..., "password": ..., "users": [...]}) and
// print them as {"<user>": "<app password>"}. Run as the web server's user.
//
// The token provider is called directly: `occ user:auth-tokens:add` would also leave an entry in the account's
// activity list and a notification, which are part of the state a trial is judged on.

define('OC_CONSOLE', 1);
require_once '/var/www/html/lib/base.php';

use OC\Authentication\Token\IProvider;
use OCP\Authentication\Token\IToken;
use OCP\Security\ISecureRandom;

const ALPHABET = ISecureRandom::CHAR_UPPER . ISecureRandom::CHAR_LOWER . ISecureRandom::CHAR_DIGITS;

$request = json_decode(stream_get_contents(STDIN), true, 8, JSON_THROW_ON_ERROR);
$provider = \OCP\Server::get(IProvider::class);
$random = \OCP\Server::get(ISecureRandom::class);
$users = \OCP\Server::get(\OCP\IUserManager::class);
$tokens = [];
foreach ($request['users'] as $name) {
    $user = $users->checkPassword($name, $request['password']);
    if ($user === false) {
        fwrite(STDERR, "cannot sign in as $name\n");
        exit(1);
    }
    $token = $random->generate(72, ALPHABET);
    $provider->generateToken($token, $user->getUID(), $user->getUID(), $request['password'], $request['name'],
                             IToken::PERMANENT_TOKEN, IToken::DO_NOT_REMEMBER);
    $tokens[$user->getUID()] = $token;
}
echo json_encode($tokens), "\n";
