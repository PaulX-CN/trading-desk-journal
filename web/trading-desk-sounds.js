/* Broker-confirmed protective fills only. No alerts from price touches. */
(function(root){
 'use strict';
 class FillAlerts {
  constructor(started=Date.now()){this.started=started;this.seen=new Set();this.initialized=false;}
  consume(fills){
   const groups=new Map();
   for(const f of fills||[]){
    if(this.seen.has(f.id))continue;
    this.seen.add(f.id);
    if(!this.initialized||f.time<this.started||!['TP','SL'].includes(f.kind))continue;
    const key=f.accountId+':'+f.orderId;
    const prior=groups.get(key);
    if(prior)prior.qty+=f.qty;else groups.set(key,{...f});
   }
   this.initialized=true;
   return [...groups.values()];
  }
 }
 class Sounds {
  constructor({AudioContext,speech=root.speechSynthesis,Utterance=root.SpeechSynthesisUtterance,onChange=()=>{}}={}){this.Context=AudioContext;this.speech=speech;this.Utterance=Utterance;this.onChange=onChange;this.context=null;this.enabled=true;this.next=0;this.unlocked=false;}
  get ready(){return this.speech&&this.Utterance?this.unlocked:this.context?.state==='running';}
  mute(){this.enabled=false;this.speech?.cancel();this.onChange();}
  async unlock(){
   if(this.enabled&&this.speech&&this.Utterance){this.unlocked=true;this.onChange();return;}
   if(!this.enabled||!this.Context)return;
   try{if(!this.context)this.context=new this.Context();if(!this.ready)await this.context.resume();}catch(e){/* Keep the visible toggle in its not-ready state. */}
   this.onChange();
  }
  play(kind){
   if(!this.enabled||!this.ready)return false;
   if(this.speech&&this.Utterance){
    const utterance=new this.Utterance(kind==='SL'?'Stop loss filled.':kind==='TP'?'Take profit filled.':'Trade alerts are on.');
    const voices=this.speech.getVoices(),english=voices.filter(v=>/^en([_-]|$)/i.test(v.lang));
    const voice=english.find(v=>v.localService&&v.default)||english.find(v=>v.localService&&/^en[-_]US$/i.test(v.lang))||english.find(v=>v.localService)||english.find(v=>v.default)||english[0];
    if(voice)utterance.voice=voice;
    utterance.lang=voice?.lang||'en-US';utterance.rate=1;utterance.volume=1;
    this.speech.speak(utterance);return true;
   }
   // Older browsers without speech synthesis keep a short audible fallback.
   const context=this.context,notes=kind==='SL'?[440,330,220]:[659.25,830.61,1046.5],start=Math.max(context.currentTime+.02,this.next);
   notes.forEach((frequency,i)=>{
    const time=start+i*.18,osc=context.createOscillator(),gain=context.createGain();
    osc.type='sine';osc.frequency.setValueAtTime(frequency,time);
    gain.gain.setValueAtTime(0,time);gain.gain.linearRampToValueAtTime(.22,time+.015);gain.gain.exponentialRampToValueAtTime(.001,time+.25);
    osc.connect(gain);gain.connect(context.destination);osc.start(time);osc.stop(time+.27);
   });
   this.next=start+.7;return true;
  }
 }
 const api={FillAlerts,Sounds};
 if(typeof module!=='undefined'&&module.exports)module.exports=api;else root.DeskSounds=api;
})(typeof window==='undefined'?globalThis:window);
