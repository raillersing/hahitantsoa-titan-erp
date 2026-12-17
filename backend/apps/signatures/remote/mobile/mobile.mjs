const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const DIGEST = /^[0-9a-f]{64}$/;
const NIL = '00000000-0000-0000-0000-000000000000';
export const validUuid = s => typeof s === 'string' && UUID.test(s) && s !== NIL;
export const validDigest = s => typeof s === 'string' && DIGEST.test(s);
export function parseLink(url) {
  const u = new URL(url); const m = /^\/sign\/remote\/([^/]+)\/([^/]+)\/?$/.exec(u.pathname);
  if (u.protocol !== 'https:' || u.username || u.password || u.search || !m || !validUuid(m[1]) || !validUuid(m[2]) || !/^#token=[0-9a-f]{64}$/.test(u.hash)) throw Error('invalid_link');
  return {tenant:m[1], invitation:m[2], token:u.hash.slice(7)};
}
export function route(scope, endpoint) {
  if (!validUuid(scope.tenant) || !validUuid(scope.invitation) || !['inspect','otp/request','otp/verify','original-pdf','submit','final-pdf'].includes(endpoint)) throw Error('invalid_route');
  return `/api/v1/signatures/remote/${scope.tenant}/${scope.invitation}/${endpoint}/`;
}
export async function sha256(bytes, subtle=globalThis.crypto?.subtle) {
  if (!subtle) throw Error('secure_context_required');
  return Array.from(new Uint8Array(await subtle.digest('SHA-256', bytes)), b=>b.toString(16).padStart(2,'0')).join('');
}
export async function checkedPdf(response, expected, subtle) {
  if (!response.ok || !/^application\/pdf(?:;|$)/i.test(response.headers.get('content-type')||'')) throw Error('invalid_pdf');
  const header = response.headers.get('X-TitanSign-PDF-SHA256');
  if (!validDigest(header) || (expected !== null && header !== expected)) throw Error('invalid_pdf');
  const limit=100*1024*1024;const declared=response.headers.get('content-length');
  if(declared!==null&&(!/^\d+$/.test(declared)||Number(declared)>limit))throw Error('invalid_pdf');
  if(!response.body)throw Error('invalid_pdf');const reader=response.body.getReader();let total=0;const chunks=[];
  try{for(;;){const {done,value}=await reader.read();if(done)break;total+=value.byteLength;if(total>limit){await reader.cancel();throw Error('invalid_pdf');}chunks.push(value);}}finally{reader.releaseLock();}
  const bytes=await new Blob(chunks).arrayBuffer();
  if (bytes.byteLength<8 || bytes.byteLength>100*1024*1024 || new TextDecoder().decode(bytes.slice(0,5))!=='%PDF-' || await sha256(bytes,subtle)!==header) throw Error('invalid_pdf');
  return new Blob([bytes],{type:'application/pdf'});
}
export function wire(scope, hash, strokes) {
  if (!validUuid(scope.invitation)||!validDigest(hash)||!Array.isArray(strokes)||strokes.length<1||strokes.length>64) throw Error('invalid_capture');
  let count=0, line=false;
  const drawing=strokes.map(s=>{
    if(!Array.isArray(s)||s.length<1) throw Error('invalid_capture');
    const p=s.map(v=>{if(!v||!Number.isFinite(v.x)||!Number.isFinite(v.y)||v.x<0||v.x>1||v.y<0||v.y>1||++count>4096)throw Error('invalid_capture');return {x:v.x,y:v.y};});
    line ||= p.some((v,i)=>i>0&&(v.x!==p[i-1].x||v.y!==p[i-1].y));return p;
  });
  if(!line) throw Error('invalid_capture');
  const out={version:'titansign-visual-v1',session_id:scope.invitation,document_sha256:hash,strokes:drawing};
  if(JSON.stringify(out).length>220000) throw Error('invalid_capture');return out;
}
export async function post(scope, endpoint, fields={}, fetcher=fetch) {
  if(!validDigest(scope.token))throw Error('invalid_link');
  const response=await fetcher(route(scope,endpoint),{method:'POST',credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer',redirect:'error',headers:{'Content-Type':'application/json'},body:JSON.stringify({...fields,token:scope.token})});
  if(!response.ok)throw Error('remote_unavailable');return response;
}
export function start({link=location.href, erase=()=>history.replaceState(null,'',location.pathname), fetcher=fetch, subtle=globalThis.crypto?.subtle, uuid=()=>crypto.randomUUID()}={}){
  const $=id=>document.getElementById(id);let scope,otp=null,grant=null,hash=null,consentHash=null,finalHash=null,strokes=[],current=null,busy=false,closed=false,submitted=false,requestKey=null;
  const status=s=>{$('status').textContent=s;};
  const clearSecrets=()=>{scope=null;otp=null;grant=null;hash=null;consentHash=null;finalHash=null;requestKey=null;strokes=[];current=null;$('code').value='';$('echo').textContent='';$('identity').textContent='';$('consent-text').textContent='';$('otp').hidden=true;$('document').hidden=true;$('final').hidden=true;const c=$('canvas');c.getContext('2d')?.clearRect(0,0,c.width,c.height);$('read').checked=false;$('consent').checked=false;};
  const terminate=()=>{closed=true;clearSecrets();status('Session fermée. Rouvrez une invitation valide si nécessaire.');};
  try{scope=parseLink(link);}catch{erase();terminate();return;}erase();
  const capture=$('canvas'),ctx=capture.getContext('2d');let count=0;
  const ready=()=>{let ink=strokes.some(s=>s.some((p,i)=>i&&(p.x!==s[i-1].x||p.y!==s[i-1].y)));$('submit').disabled=closed||busy||submitted||!grant||!$('read').checked||!$('consent').checked||!ink;};
  const lock=state=>{busy=state;for(const id of ['request','verify','preview','clear','download'])$(id).disabled=state; if(!otp)$('verify').disabled=true; if(!grant)$('preview').disabled=true;ready();};
  const run=async fn=>{if(busy||closed)return;lock(true);try{await fn();}catch{if(!closed)status('Opération non confirmée. Vérifiez le lien ou réessayez après une minute. En cas de doute après signature, contactez Ergon.');}finally{if(!closed)lock(false);}};
  const json=async(endpoint,fields)=>await (await post(scope,endpoint,fields,fetcher)).json();
  const save=(blob,name)=>{const url=URL.createObjectURL(blob);const a=document.createElement('a');a.href=url;a.download=name;a.rel='noreferrer';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);};
  const auth=()=>({otp_id:otp,remote_session:grant});
  $('request').onclick=()=>run(async()=>{otp=null;grant=null;$('code').value='';$('echo').textContent='';const d=await json('otp/request',{});if(closed)return;if(!validUuid(d.otp_id))throw Error();otp=d.otp_id;if(typeof d.simulated_otp_code==='string'&&/^\d{6}$/.test(d.simulated_otp_code))$('echo').textContent='Code de recette simulé : '+d.simulated_otp_code;status('Saisissez le code de recette.');});
  $('verify').onclick=()=>run(async()=>{const code=$('code').value;if(!/^\d{6}$/.test(code)||!otp)throw Error();const d=await json('otp/verify',{otp_id:otp,code});if(closed)return;$('code').value='';$('echo').textContent='';if(d.verified!==true||d.otp_id!==otp||!validDigest(d.remote_session)||!validDigest(d.document_sha256)||!validDigest(d.consent_sha256)||typeof d.consent_text!=='string')throw Error();grant=d.remote_session;hash=d.document_sha256;consentHash=d.consent_sha256;$('identity').textContent=typeof d.signer_name==='string'?d.signer_name:'';$('consent-text').textContent=d.consent_text;$('otp').hidden=true;$('document').hidden=false;status('Code vérifié. Consultez le PDF exact.');});
  $('preview').onclick=()=>run(async()=>{const response=await post(scope,'original-pdf',auth(),fetcher);const pdf=await checkedPdf(response,hash,subtle);if(closed)return;save(pdf,'document-original.pdf');$('read').disabled=false;$('consent').disabled=false;status('PDF vérifié. Ouvrez le fichier téléchargé avant de signer.');});
  function point(e){const r=capture.getBoundingClientRect();return{x:Math.round(Math.max(0,Math.min(1,(e.clientX-r.left)/r.width))*1000000)/1000000,y:Math.round(Math.max(0,Math.min(1,(e.clientY-r.top)/r.height))*1000000)/1000000};}
  function paint(a,b){ctx.beginPath();ctx.moveTo(a.x*900,a.y*300);ctx.lineTo(b.x*900,b.y*300);ctx.lineWidth=3;ctx.lineCap='round';ctx.strokeStyle='#14283b';ctx.stroke();}
  capture.onpointerdown=e=>{if(closed||busy||submitted||!grant||$('read').disabled||current||strokes.length>=64||count>=4096||!e.isPrimary||e.button!==0)return;current={id:e.pointerId,points:[point(e)]};strokes.push(current.points);count++;capture.setPointerCapture(e.pointerId);};
  capture.onpointermove=e=>{if(!current||current.id!==e.pointerId||count>=4096||busy||closed)return;const p=point(e),a=current.points.at(-1);if(p.x===a.x&&p.y===a.y)return;current.points.push(p);count++;paint(a,p);ready();};
  const end=e=>{if(current?.id===e.pointerId){current=null;ready();}};capture.onpointerup=end;capture.onpointercancel=end;capture.onlostpointercapture=end;
  $('clear').onclick=()=>{if(busy||submitted)return;strokes=[];current=null;count=0;ctx.clearRect(0,0,900,300);ready();};$('read').onchange=ready;$('consent').onchange=ready;
  $('submit').onclick=()=>run(async()=>{if(!grant||!$('read').checked||!$('consent').checked||submitted)throw Error();const visual=wire(scope,hash,strokes);requestKey ||= uuid();submitted=true;let d;try{d=await json('submit',{...auth(),consent_sha256:consentHash,idempotency_key:requestKey,visual_payload:visual});}catch{status('Résultat incertain. Ne signez pas une deuxième fois ; contactez Ergon.');$('document').hidden=true;return;}if(closed)return;$('document').hidden=true;$('final').hidden=false;ctx.clearRect(0,0,900,300);strokes=[];current=null;if(d.state==='completed'&&validDigest(d.finalization?.signed_pdf_sha256)&&d.finalization?.original_pdf_sha256===hash){finalHash=d.finalization.signed_pdf_sha256;$('result').textContent=d.finalization.projection_status==='projected'?'Signature finalisée et projection ERP confirmée.':'Signature finalisée ; projection ERP à vérifier.';}else if(d.state==='staged'){$('result').textContent='Preuve enregistrée. La finalisation n’est pas encore confirmée.';}else{$('result').textContent='Résultat non confirmé. Contactez Ergon.';$('download').hidden=true;}status('Consultez le résultat ci-dessous.');});
  $('download').onclick=()=>run(async()=>{const pdf=await checkedPdf(await post(scope,'final-pdf',auth(),fetcher),finalHash,subtle);if(closed)return;save(pdf,'document-signe.pdf');status('PDF final vérifié et téléchargé.');});
  $('exit').onclick=terminate;window.addEventListener('pagehide',terminate);window.addEventListener('pageshow',e=>{if(e.persisted)terminate();});
  // OTP request itself checks the invitation; avoid spending a sixth rate-limit slot.
  $('otp').hidden=false;status('Lien reçu. Demandez un code de recette pour le vérifier.');
}
if(typeof document!=='undefined' && location.pathname.startsWith('/sign/remote/'))start();
