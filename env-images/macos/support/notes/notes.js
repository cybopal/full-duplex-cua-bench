function run(argv) {
  let currentStep = 'notes.input', currentKind = 'property';
  function read(name, op) { currentStep = name; currentKind = 'property'; return op(); }
  function command(name, op) { currentStep = name; currentKind = 'command'; return op(); }
  function fail(code, step) { throw {semantic: true, code: code, step: step}; }
  function one(xs, step) { if (xs.length !== 1) fail(xs.length ? 'AMBIGUOUS' : 'NOT_FOUND', step); return xs[0]; }
  // credential containment: remove whole sensitive lines before truncation.
  function clean(value) { return String(value).split(/\r?\n/).filter(x => !/token|password|secret|auth/i.test(x)).join('\n').slice(0, 200); }
  try {
    read('notes.Foundation', () => ObjC.import('Foundation'));
    currentStep = 'notes.input';
    const q = JSON.parse(ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(argv[0], $.NSUTF8StringEncoding, null)));
    const N = read('notes.application', () => Application('com.apple.Notes'));
    function snapshot() {
      const out = {accounts: [], folders: [], notes: []};
      read('notes.accounts', () => N.accounts()).forEach(a => {
        const aid = read('account.id', () => a.id());
        const df = read('account.defaultFolder', () => a.defaultFolder());
        out.accounts.push({id: aid, name: read('account.name', () => a.name()), default_folder_id: read('defaultFolder.id', () => df.id())});
        function visit(f) {
          const fid = read('folder.id', () => f.id());
          if (out.folders.some(x => x.id === fid)) return;
          const parent = read('folder.container', () => f.container());
          out.folders.push({id: fid, account_id: aid, name: read('folder.name', () => f.name()),
            container_id: read('folder.container.id', () => parent.id()), shared: read('folder.shared', () => f.shared())});
          read('folder.notes', () => f.notes()).forEach(n => {
            const container = read('note.container', () => n.container());
            out.notes.push({id: read('note.id', () => n.id()), account_id: aid,
              folder_id: read('note.container.id', () => container.id()), name: read('note.name', () => n.name()),
              plaintext: read('note.plaintext', () => n.plaintext()), shared: read('note.shared', () => n.shared()),
              protected: read('note.protected', () => n.passwordProtected())});
          });
          read('folder.folders', () => f.folders()).forEach(visit);
        }
        read('account.folders', () => a.folders()).forEach(visit);
      });
      return out;
    }
    function account() { return one(read('notes.accounts', () => N.accounts()).filter(a => read('account.name', () => a.name()) === q.account), 'notes.account'); }
    function folder(a, id) { return one(read('account.folders', () => a.folders()).filter(f => read('folder.id', () => f.id()) === id), 'notes.folder'); }
    function note(a, id) { return one(read('account.notes', () => a.notes()).filter(n => read('note.id', () => n.id()) === id), 'notes.read'); }
    let result;
    if (q.op === 'snapshot') result = snapshot();
    else if (q.op === 'activate') { command('notes.activate', () => N.activate()); result = {activated: true}; }
    else if (q.op === 'selection') result = {ids: read('notes.selection', () => N.selection()).map(n => read('selection.id', () => n.id()))};
    else {
      const a = account();
      if (q.op === 'create_folder') {
        const folders = read('account.folders', () => a.folders);
        const item = command('notes.Folder', () => N.Folder({name: q.name}));
        command('folders.push', () => folders.push(item)); result = {written: true};
      } else if (q.op === 'create_note') {
        const f = folder(a, q.folder_id), notes = read('folder.notes', () => f.notes);
        const item = command('notes.Note', () => N.Note({body: q.html}));
        command('notes.push', () => notes.push(item)); result = {written: true};
      } else if (q.op === 'show') {
        const n = note(a, q.id), container = read('note.container', () => n.container());
        command('notes.show.container', () => N.show(container));
        command('notes.show.note', () => N.show(n, {separately: false}));
        command('notes.activate', () => N.activate()); result = {shown: true};
      } else if (q.op === 'delete_note') {
        const n = note(a, q.id); command('notes.delete.note', () => N.delete(n)); result = {written: true};
      } else if (q.op === 'delete_folder') {
        const f = folder(a, q.id); command('notes.delete.folder', () => N.delete(f)); result = {written: true};
      } else fail('SCRIPT_FAILED', 'notes.write');
    }
    return JSON.stringify({ok: true, result: result});
  } catch (e) {
    const step = e.semantic ? e.step : currentStep;
    const diag = {message: clean(e.semantic ? e.code + ': ' + e.step : String(e)), number: Number.isInteger(e.errorNumber) ? e.errorNumber : null};
    diag[currentKind] = clean(step);
    return JSON.stringify({ok: false, error: {code: e.semantic ? e.code : 'SCRIPT_FAILED', step: step}, diag: diag});
  }
}
