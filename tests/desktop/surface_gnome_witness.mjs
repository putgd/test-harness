import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const path=process.argv[2] ?? new URL('../../tools/lab/surface_driver/compositor/gnome-witness/extension.js',import.meta.url);
let code=fs.readFileSync(path,'utf8').replace(/^import .*;\n/gm,'').replace('export default class LabWitness','class LabWitness');
const callbacks=new Map();
let unexported=false;
const native={display:{connect:(signal,cb)=>(callbacks.set(signal,cb),signal),disconnect:id=>callbacks.delete(id)}};
const fake={global:native,Atk:{Object:{prototype:{get_name(){return this.objectName;},get_role(){return this.objectRole;}}}},GLib:{uuid_string_random:()=> 'epoch',get_monotonic_time:()=>1000},
 Gio:{DBusExportedObject:{wrapJSObject:()=>({export(){},unexport(){unexported=true}})},DBus:{session:{}}},
 Meta:{KeyBindingFlags:{NONE:'no flags'},KeyBindingAction:{NONE:0},GrabOp:{MOVING:1,RESIZING_SE:24577}},Extension:class {}};
vm.createContext(fake);vm.runInContext(code+'\nthis.Witness=LabWitness;',fake);
const w=new fake.Witness();w.enable();
// A key somebody holds is taken; a free one is tried and given straight back.
const back=[];
native.display.grab_accelerator=(key,flags)=>(assert.equal(flags,'no flags'),key==='<Control><Shift>1'?0:7);native.display.ungrab_accelerator=id=>back.push(id);
assert.deepEqual(JSON.parse(w.Taken('["<Control><Shift>1","<Control><Shift>2"]')),['<Control><Shift>1']);
assert.deepEqual(back,[7]);
// The bus knows only what the XML names, and what it names has to exist.
const xml=vm.runInContext('XML',fake);
for(const [,name] of xml.matchAll(/<method name="(\w+)"/g))assert.equal(typeof w[name],'function',name);
assert.match(xml,/<method name="Taken"><arg type="s" direction="in"\/><arg type="s" direction="out"\/><\/method>/);
const window={get_id:()=>11,get_pid:()=>50};
callbacks.get('grab-op-begin')(native.display,window,24577);
callbacks.get('grab-op-end')(native.display,window,24577);
let snapshot=JSON.parse(w.Grabs());
assert.equal(snapshot.epoch,'epoch');assert.equal(snapshot.events[0].kind,'resize');
assert.equal(snapshot.events[0].operation,'RESIZING_SE');assert.equal(snapshot.events[0].window_id,11);
assert.equal(snapshot.events[0].phase,'begin');assert.equal(snapshot.events[1].phase,'end');
for(let i=0;i<300;i++)callbacks.get('grab-op-begin')(native.display,window,1);
snapshot=JSON.parse(w.Grabs());assert.equal(snapshot.events.length,256);assert.equal(snapshot.serial,302);
w.disable();assert.equal(callbacks.size,0);assert.equal(unexported,true);
// StLabel's accessible object supplies its role/name even when the actor's
// override properties still contain their defaults. Match the exported ATK
// object, as the live AT-SPI banner does (#926).
const labelActor = {
    get_transformed_position: () => [830, 30], get_transformed_size: () => [200, 20],
    get_accessible_name: () => null, accessible_role: 0,
    get_text: () => 'Upload complete',
    get_accessible: () => ({objectName: 'Upload complete', objectRole: 28,
        get_name: () => {throw new TypeError('Atk.Action.get_name needs an index');}}),
};
fake.labelActor = labelActor;
const description = vm.runInContext('actorDescription(labelActor)', fake);
assert.equal(description.role, 28);
assert.equal(description.accessible, 'Upload complete');
console.log('GNOME witness signal lifecycle passed');

// A selector belongs to the extension's exact request/actor, never its name.
const child={}, foreign={};
let picked=child, owner=':1.50';
const selector={mapped:true,visible:true,_closed:false,_grab:{},
    contains:actor=>actor===child,
    get_transformed_position:()=>[0,0],get_transformed_size:()=>[1280,800],
    get_accessible:()=>({objectName:'Capture region',objectRole:1})};
const request={id:'request-1',sender:owner,selector,stage:'region-select',action:'region'};
const extension={_enabled:true,_selector:selector,_requests:new Map([[request.id,request]])};
fake.Main={sessionMode:{isLocked:false},extensionManager:{lookup:()=>({stateObj:extension})}};
w.metadata={version:7};
let overviewHides=0;
fake.Main.overview={visible:true,animationInProgress:false,hide(){overviewHides++;this.visible=false;}};
assert.equal(JSON.parse(w.Desktop()).overviewVisible,true);
fake.Main.sessionMode.isLocked=true;
assert.equal(w.HideOverview(),false);assert.equal(overviewHides,0);
assert.equal(JSON.parse(w.Desktop()).locked,true);
fake.Main.sessionMode.isLocked=false;
assert.equal(w.HideOverview(),true);assert.equal(overviewHides,1);
assert.deepEqual(JSON.parse(w.Desktop()),{overviewVisible:false,overviewAnimating:false,locked:false,witnessVersion:7,nativeHelperEnabled:true});
fake.GLib.Variant=class{};fake.GLib.VariantType=class{};
fake.Gio.DBusCallFlags={NONE:0};fake.Clutter={PickMode:{REACTIVE:1}};
fake.Gio.DBus.session.call_sync=(_bus,_path,_iface,method)=>({deep_unpack:()=>[method==='GetNameOwner'?owner:50]});
fake.global.stage={get_actor_at_pos:()=>picked,get_key_focus:()=>child};
let result=JSON.parse(w.Selector('{"point":[40,50]}'));
assert.equal(result.client_pid,50);assert.equal(result.pointer,true);assert.equal(result.keyboard,true);
picked=foreign;assert.equal(JSON.parse(w.Selector('{"point":[40,50]}')).pointer,false);
request.selector=foreign;assert.deepEqual(JSON.parse(w.Selector('{}')),{});
request.selector=selector;owner=':1.99';assert.deepEqual(JSON.parse(w.Selector('{}')),{});
owner=request.sender;fake.Main.sessionMode.isLocked=true;assert.deepEqual(JSON.parse(w.Selector('{}')),{});
console.log('GNOME owned selector reference, sender and occlusion refusals passed');

// X11 panel input must land in the exact indicator or its own open popup.
fake.Main.sessionMode.isLocked = false;
fake.Meta.WindowActor = class {};
fake.Atk.Role = {MENU_ITEM: 34};
fake.GLib.file_read_link = () => '70';
let serial = 0;
fake.GLib.uuid_string_random = () => String(++serial);
const actor = (name, parent = null) => ({
    visible: true, mapped: true, reactive: true, get_parent: () => parent, get_children: () => [],
    get_transformed_position: () => [0, 0], get_transformed_size: () => [100, 40],
    get_accessible: () => ({objectName: name, objectRole: 28}),
    contains: () => false,
});
const indicator = () => {
    const button = actor('put.gd');
    button._indicator = {_proxy: {get_name_owner: () => ':1.8', get_object_path: () => '/StatusNotifierItem'}};
    button.contains = other => other.get_parent() === button;
    const popup = actor('');
    popup.contains = other => other.get_parent() === popup;
    button.menu = {actor: popup, isOpen: true};
    return button;
};
const first = indicator(), second = indicator();
const panel = fake.Main.panel = {statusArea: {first, second}, contains: a => a === first || a === second};
const pick = a => {
    picked = a;
    return JSON.parse(w.TrayPick(10, 10));
};
const icon = pick(actor('', first));
assert.equal(icon.part, 'icon');
assert.equal(icon.pid, 70);
assert.equal(icon.owner, ':1.8');
assert.equal(icon.path, '/StatusNotifierItem');
assert.ok(icon.actor);
assert.ok(icon.source);
const menuRow = button => Object.assign(actor('Capture window', button.menu.actor), {
    reactive: true, get_accessible: () => ({objectName: 'Capture window', objectRole: 34}),
});
const row = menuRow(first);
assert.equal(pick(row).source, icon.source);
assert.equal(pick(row).part, 'row');
assert.deepEqual(pick(row).rowRect, [0, 0, 100, 40]);
assert.equal(pick(row).actor, pick(row).actor);
assert.notEqual(pick(row).actor, pick(menuRow(first)).actor);
const proxy = first._indicator._proxy;
for (const bad of [undefined, {}, {...proxy, get_name_owner: () => null}, {...proxy, get_object_path: () => ''}]) {
    first._indicator._proxy = bad;
    assert.deepEqual(pick(first), {});
    assert.deepEqual(pick(row), {});
}
first._indicator._proxy = proxy;
fake.Main.overview.animationInProgress = true;
assert.deepEqual(pick(row), {});
fake.Main.overview.animationInProgress = false;
assert.notEqual(pick(menuRow(second)).source, icon.source);
row.reactive = false;
assert.deepEqual(pick(row), {});
row.reactive = true;
row.sensitive = false;
assert.deepEqual(pick(row), {});
row.sensitive = true;
const originalPopup = first.menu.actor;
first.menu.actor = second.menu.actor;
assert.notEqual(pick(first).source, icon.source);
assert.deepEqual(pick(row), {});
first.menu.actor = originalPopup;
assert.deepEqual(pick(first.menu.actor), {});
assert.deepEqual(pick(actor('put.gd')), {});
first.menu.isOpen = false;
assert.deepEqual(pick(row), {});
first.menu.isOpen = true;
first.mapped = false;
assert.deepEqual(pick(row), {});
first.mapped = true;
panel.statusArea.duplicate = first;
assert.deepEqual(pick(row), {});
delete panel.statusArea.duplicate;
const client = Object.assign(new fake.Meta.WindowActor(), actor('put.gd', first));
assert.deepEqual(pick(client), {});
fake.Main.sessionMode.isLocked = true;
assert.deepEqual(pick(first), {});
console.log('GNOME tray ownership and occlusion refusals passed');
