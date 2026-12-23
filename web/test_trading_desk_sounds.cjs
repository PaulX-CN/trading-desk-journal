const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const {FillAlerts,Sounds}=require('./trading-desk-sounds.js');
const feed=new FillAlerts(100),f={id:'1:1',accountId:1,orderId:7,time:110,kind:'TP',qty:1};
assert.deepEqual(feed.consume([f]),[]); // Loading an old day is silent.
assert.deepEqual(feed.consume([f]),[]);
let notices=feed.consume([f,{...f,id:'1:2',qty:2},{...f,id:'1:3',qty:3}]);
assert.equal(notices.length,1);assert.equal(notices[0].qty,5);
assert.deepEqual(feed.consume([{...f,id:'1:2',qty:2},{...f,id:'1:3',qty:3}]),[]);
assert.deepEqual(feed.consume([{...f,id:'2:1',accountId:2,time:99}]),[]); // Account history isn't a new fill.
notices=feed.consume([{...f,id:'2:2',accountId:2,kind:'SL',time:120}]);assert.equal(notices[0].kind,'SL');
assert.deepEqual(feed.consume([{...f,id:'1:9',kind:'entry'}]),[]);
const notes=[];
class Context{
 constructor(){this.state='suspended';this.currentTime=0;this.destination={};}
 async resume(){this.state='running';}
 createOscillator(){return {frequency:{setValueAtTime:f=>notes.push(f)},connect(){},start(){},stop(){}};}
 createGain(){return {gain:{setValueAtTime(){},linearRampToValueAtTime(){},exponentialRampToValueAtTime(){}},connect(){}};}
}
(async()=>{
 const sounds=new Sounds({AudioContext:Context});assert.equal(sounds.play('SL'),false);
 await sounds.unlock();assert.equal(sounds.play('TP'),true);assert.deepEqual(notes,[659.25,830.61,1046.5]);
 notes.length=0;sounds.play('SL');assert.deepEqual(notes,[440,330,220]);sounds.enabled=false;notes.length=0;assert.equal(sounds.play('TP'),false);assert.equal(notes.length,0);
 const spoken=[];let cancelled=false;
 const speaker=new Sounds({speech:{getVoices:()=>[{lang:'en-US'},{lang:'zh-CN',localService:true}],speak:u=>spoken.push(u),cancel:()=>cancelled=true},Utterance:class{constructor(text){this.text=text;}}});
 assert.equal(speaker.play('TP'),false);await speaker.unlock();speaker.play('TP');speaker.play('SL');speaker.play('preview');
 assert.deepEqual(spoken.map(u=>u.text),['Take profit filled.','Stop loss filled.','Trade alerts are on.']);assert.equal(spoken[0].voice.lang,'en-US');speaker.mute();assert.equal(cancelled,true);assert.equal(speaker.play('SL'),false);
 const html=fs.readFileSync(__dirname+'/trading-desk.html','utf8');assert.ok(html.includes('id="fillSound"'));assert.ok(html.includes('/trading-desk-sounds.js'));
 const source=fs.readFileSync(__dirname+'/trading-desk.js','utf8'),button={};
 const ctx={desk:{position:{managed:true,addition:{qty:3,reason:''}}},live:{},commandBusy:false,$:()=>button};vm.createContext(ctx);
 vm.runInContext(source.slice(source.indexOf('function renderAddition()'),source.indexOf('function renderTable()')),ctx);
 ctx.renderAddition();assert.equal(button.textContent,'补到满仓 · +3 手');assert.equal(button.disabled,false);
 ctx.desk.position.addition={qty:0,reason:'仅半仓入场可补仓'};ctx.renderAddition();assert.equal(button.disabled,true);assert.equal(button.title,'仅半仓入场可补仓');
 ctx.desk.position.addition={qty:2,refillVersion:'snapshot'};ctx.renderAddition();
 assert.equal(button.textContent,'加回 2 手');assert.equal(button.disabled,false);
 const actions=[];ctx.attempt=fn=>fn();ctx.action=(name,data)=>actions.push([name,data.maxQty,data.refillVersion]);
 vm.runInContext(source.slice(source.indexOf("$('addPosition').onclick="),source.indexOf("$('limitPrice').oninput=")),ctx);
 button.onclick();assert.deepEqual(actions,[['add',2,'snapshot']]);
 ctx.desk.position.addition={qty:0,reason:'已恢复原手数'};ctx.renderAddition();assert.equal(button.disabled,true);
 ctx.desk.position=null;ctx.renderAddition();assert.equal(button.hidden,true);
 console.log('Protective fill deduplication, audio unlock/mute, English speech, fallback tones and add-to-full UI passed.');
})().catch(e=>{console.error(e);process.exitCode=1});
