ObjC.import('Foundation');
ObjC.import('AppKit');
function run(argv) {
  var currentStep='textedit.input';
  function at(name, fn) { currentStep='textedit.'+name; return fn(); }
  function diagnostic(e) {
    const message=String(e).split('\n').filter(line=>!/token|password|secret|auth/i.test(line)).join('\n').slice(0,200);
    return {message:message,number:e.errorNumber||null,property:currentStep};
  }
  function fail(code) { throw {semantic:code}; }
  function checkRead(value) {
    const resolved=at('resolve_read_path',()=>ObjC.unwrap($(value).stringByResolvingSymlinksInPath));
    for (const path of [value,resolved]) {
      if(path.split('/').some(x=>/^(?:\.codex|auth.*\.json|token|codex[-_]home.*)$/i.test(x))) fail('PATH_FORBIDDEN');
    }
  }
  function checkWrite(value) {
    checkRead(value);
    if(!value.startsWith('/Users/admin/QA/') || value.split('/').some(x=>x==='..') ||
       at('resolve_write_path',()=>ObjC.unwrap($(value).stringByResolvingSymlinksInPath))!==value) fail('SCOPE_VIOLATION');
  }
  function doc(d) {
    const path=at('path',()=>d.path());
    if(path!==null && path!==undefined && path!=='') checkRead(String(path));
    return {name:at('name',()=>d.name()),path:path===null || path===undefined || path===''?null:String(path),modified:at('modified',()=>d.modified()),text:at('text',()=>d.text())};
  }
  function equal(a,b) { return ['name','path','modified'].every(k=>a[k]===b[k]) && a.text.replace(/\r\n?/g,'\n')===b.text.replace(/\r\n?/g,'\n'); }
  try {
    const raw=at('input',()=>$.NSString.stringWithContentsOfFileEncodingError(argv[0],$.NSUTF8StringEncoding,null));
    const p=JSON.parse(ObjC.unwrap(raw));
    // Native running probe cannot send a launch Apple Event to TextEdit.
    const running=at('native_running',()=>$.NSRunningApplication.runningApplicationsWithBundleIdentifier('com.apple.TextEdit').count)>0;
    if(!running && p.op==='snapshot')return JSON.stringify({ok:true,result:{running:false,frontmost:false,documents:[],windows:[]}});
    if(!running && p.op==='setup_quit')return JSON.stringify({ok:true,result:{written:false}});
    if(!running && p.op.startsWith('setup_'))fail('CONFLICT');
    const app=at('application',()=>Application('com.apple.TextEdit'));
    function snapshot() {
      if(!at('running',()=>app.running())) return {running:false,frontmost:false,documents:[],windows:[]};
      return {running:true,frontmost:at('frontmost',()=>app.frontmost()),documents:at('documents',()=>app.documents()).map(doc),windows:at('windows',()=>app.windows()).map(w=>({id:at('id',()=>w.id()),name:at('name',()=>w.name()),index:at('index',()=>w.index()),visible:at('visible',()=>w.visible())}))};
    }
    function match(path) {
      const ds=at('documents',()=>app.documents()).filter(d=>doc(d).path===path);
      if(ds.length!==1)fail('AMBIGUOUS');return ds[0];
    }
    if(p.op==='snapshot')return JSON.stringify({ok:true,result:snapshot()});
    if(p.op==='setup_open') {
      p.paths.forEach(checkWrite);
      p.paths.forEach(path=>at('open',()=>app.open(Path(path))));
      at('activate',()=>app.activate());
    } else if(p.op==='setup_close_empty'||p.op==='setup_quit') {
      const ds=at('documents',()=>app.documents());
      const current=ds.map(doc);
      if(current.length!==p.documents.length || !current.every((d,i)=>equal(d,p.documents[i])))fail('CONFLICT');
      const extras=[];
      current.forEach((d,i)=>{
        if(p.paths.includes(d.path)) {
          if(d.modified)fail('CONFLICT');
        } else {
          if(d.path!==null||d.modified!==false||d.text!=='')fail('SCOPE_VIOLATION');
          extras.push(i);
        }
      });
      if(p.op==='setup_quit') {
        at('quit',()=>app.quit({saving:'no'}));
      } else {
        // Resolve all document references before deletion; no title-only matching.
        const targets=extras.map(i=>({ref:ds[i],expected:current[i]}));
        targets.reverse().forEach(t=>{
          if(!equal(doc(t.ref),t.expected))fail('CONFLICT');
          at('document.close',()=>t.ref.close({saving:'no'}));
        });
        return JSON.stringify({ok:true,result:{closed_empty_count:targets.length}});
      }
    } else if(p.op==='open'||p.op==='activate_document') {
      checkWrite(p.path);
      at('open',()=>app.open(Path(p.path)));at('activate',()=>app.activate());
    } else if(p.op==='close_declared') {
      const ds=p.documents.map(e=>{checkWrite(e.path);const d=match(e.path);if(!equal(doc(d),e)||at('modified',()=>d.modified()))fail('CONFLICT');return d;});
      ds.forEach(d=>at('document.close',()=>d.close({saving:'no'})));
    } else if(p.op==='close_new_empty') {
      const ws=at('windows',()=>app.windows()).filter(w=>at('id',()=>w.id())===p.window_id);
      const ds=at('documents',()=>app.documents()).filter(d=>at('name',()=>d.name())===p.expected.name);
      if(ws.length!==1||ds.length!==1||at('name',()=>ws[0].name())!==p.expected.name)fail('AMBIGUOUS');
      if(p.expected.name!=='Untitled'||!equal(doc(ds[0]),p.expected)||p.expected.path!==null||p.expected.text!==''||p.expected.modified!==false)fail('SCOPE_VIOLATION');
      at('window.close',()=>ws[0].close({saving:'no'}));
    } else fail('SCRIPT_FAILED');
    return JSON.stringify({ok:true,result:{written:true}});
  } catch(e) {
    return JSON.stringify({ok:false,error:{code:e.semantic||'SCRIPT_FAILED',step:currentStep},diag:diagnostic(e)});
  }
}
