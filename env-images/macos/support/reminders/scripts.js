function run(argv) {
  let property='input',command='read input';
  function read(obj,key){property=key;return obj[key]();}
  function clean(value){return String(value).split(/\r?\n/).filter(x=>!/token|password|secret|auth/i.test(x)).join('\n').slice(0,200);}
  try {
    ObjC.import('Foundation');
    const p=JSON.parse(ObjC.unwrap($.NSString.stringWithContentsOfFileEncodingError(argv[0],$.NSUTF8StringEncoding,null)));
    const a=Application('Reminders');command=p.op;property='';
    function date(v){ if(v===null || v===undefined) return null; if(!(v instanceof Date)||isNaN(v.getTime())) throw Error("Invalid or ambiguous "+property); return v.toISOString(); }
    function day(v){if(v===null||v===undefined)return null;return date(v).slice(0,10);}
    function one(xs){if(xs.length!==1)throw Error("Invalid or ambiguous "+property);return xs[0];}
    function account(){return one(read(a,'accounts').filter(x=>read(x,'id')===p.account_id));}
    function list(){return one(read(account(),'lists').filter(x=>read(x,'id')===p.list_id));}
    if(p.op==='snapshot') {
      // A running background app can expose only a title-bar shell (out6).
      // One setup activation/boundary; native.py independently checks foreground.
      read(a,'activate');delay(1.5);
      const accounts=read(a,'accounts').map(ac=>({id:read(ac,'id'),name:read(ac,'name')}));
      const lists=[];const items=[];
      read(a,'accounts').forEach(ac=>read(ac,'lists').forEach(l=>{
        lists.push({id:read(l,'id'),account_id:read(ac,'id'),name:read(l,'name'),color:read(l,'color'),emblem:read(l,'emblem')});
        read(l,'reminders').forEach(r=>items.push({id:read(r,'id'),list_id:read(l,'id'),account_id:read(ac,'id'),name:read(r,'name'),body:read(r,'body'),completed:read(r,'completed'),priority:read(r,'priority'),flagged:read(r,'flagged'),allday:day(read(r,'alldayDueDate')),allday_raw:date(read(r,'alldayDueDate')),due:date(read(r,'dueDate')),completion:date(read(r,'completionDate')),remind_me:date(read(r,'remindMeDate'))}));
      }));
      return JSON.stringify({ok:true,result:{accounts:accounts,lists:lists,items:items,default_account_id:read(read(a,'defaultAccount'),'id'),default_list_id:read(read(a,'defaultList'),'id')}});
    }
    if(p.op==='ensure_list'){const ac=account();property='lists.push';ac.lists.push(a.List({name:p.name}));}
    else if(p.op==='ensure_reminder'){
      const props={name:p.name,body:p.body,priority:p.priority,completed:false,flagged:false};
      if(p.allday!==null){property='alldayDueDate';const tz=$.NSTimeZone.timeZoneWithName(p.allday.timezone);if(!tz)throw Error("Invalid or ambiguous "+property);props.alldayDueDate=new Date(p.allday.date+'T12:00:00'+p.allday.offset);}
      const l=list();property='reminders.push';l.reminders.push(a.Reminder(props));
    } else if(p.op==='reset_declared') {
      // Parent's exact child inventory checked again immediately before deletion.
      const l=list();const ids=read(l,'reminders').map(r=>read(r,'id')).sort();
      if(JSON.stringify(ids)!==JSON.stringify(p.child_ids.slice().sort()))throw Error("Invalid or ambiguous "+property);
      property='delete';a.delete(l);
    } else if(p.op==='show') {
      const l=list();const target=p.reminder_id===null?l:one(read(l,'reminders').filter(x=>read(x,'id')===p.reminder_id));
      property='show';a.show(target);read(a,'activate');
    } else throw Error("Invalid or ambiguous "+property);
    return JSON.stringify({ok:true,result:{written:true}});
  }catch(e){return JSON.stringify({ok:false,error:{code:'SCRIPT_FAILED',step:'script'},diag:{message:clean(e.message||e),number:Number.isInteger(e.number)?e.number:null,property:clean(property),command:clean(command)}});}
}
