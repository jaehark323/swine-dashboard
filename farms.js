/* '농장수' 탭 추가 모듈: index.html 맨 아래(</body> 바로 위)에 <script src="farms.js"></script> 한 줄만 추가하면 됩니다. */
(function(){
  if(typeof TABS==="undefined"||typeof render==="undefined"||typeof S==="undefined")return;
  let F=null,bad=false,sp=null,mode="heads";
  const nf=(n,d=0)=>Number(n).toLocaleString("ko-KR",{maximumFractionDigits:d});
  const compact=n=>n>=1e8?(n/1e8).toFixed(1)+"억":n>=1e4?(n/1e4).toFixed(n>=1e5?0:1)+"만":nf(n);
  const pct=(a,b)=>b?((a-b)/b*100):0;
  const sgn=n=>n>0?"+":n<0?"-":"";
  const k=n=>n>0?"up":n<0?"down":"";
  const T={인천:[0,0],서울:[1,0],강원:[2,0],경기:[1,1],충남:[0,2],세종:[1,2],충북:[2,2],경북:[3,2],전북:[0,3],대전:[1,3],대구:[3,3],울산:[4,3],전남:[0,4],광주:[1,4],경남:[2,4],부산:[3,4],제주:[0,5]};

  const css=document.createElement("style");
  css.textContent=`nav button{font-size:10px!important;padding-left:0!important;padding-right:0!important}nav button .i{font-size:18px!important}
  .ftile{display:grid;grid-template-columns:repeat(5,1fr);gap:4px;max-width:360px;margin:0 auto}
  .ftile div{aspect-ratio:1.2;border-radius:8px;display:flex;flex-direction:column;align-items:center;justify-content:center;font-size:12px;background:var(--bg);color:var(--sub);line-height:1.2}
  .ftile div b{font-size:13px}`;
  document.head.appendChild(css);

  function tile(list){
    const val=x=>mode==="heads"?x.heads:x.farms, mx=Math.max(1,...list.map(val)), by={};
    list.forEach(x=>by[x.name]=x);
    return `<div class="ftile">`+Object.entries(T).map(([n,[x,y]])=>{
      const d=by[n],v=d?val(d):0,a=v?(.18+.82*v/mx):0;
      return `<div style="grid-column:${x+1};grid-row:${y+1};${v?`background:rgba(11,122,62,${a.toFixed(2)});color:${a>.55?"#fff":"inherit"}`:""}">${n}<b>${v?compact(v):""}</b></div>`;
    }).join("")+`</div>`;
  }
  const seg=()=>`<div class="seg"><button type="button" class="${mode==="heads"?"on":""}" data-fmode="heads">사육두수</button><button type="button" class="${mode==="farms"?"on":""}" data-fmode="farms">농장수</button></div>`;

  function view(){
    if(bad)return `<div class="card wide"><h2>축종별 농장수·사육두수</h2><div class="sub" style="font-size:14px;line-height:1.6">아직 데이터가 없습니다. 'Update farms' 워크플로를 실행하면 표시됩니다. (키·설정은 안내 참고)</div></div>`;
    if(!F)return `<div class="card wide"><div class="sub">불러오는 중…</div></div>`;
    const order=F.order||Object.keys(F.species);
    if(!sp||!F.species[sp])sp=order[0];
    const d=F.species[sp], prev=F.prev&&F.prev.species&&F.prev.species[sp];
    const per=d.farms?d.heads/d.farms:0, tot=d.heads||1, totf=d.farms||1;
    const chg=(a,b)=>b?`<div class="${k(a-b)} sub">${sgn(a-b)}${nf(Math.abs(a-b))} (${sgn(a-b)}${Math.abs(pct(a,b)).toFixed(1)}%) · ${F.prev.date} 대비</div>`:`<div class="sub">변화는 다음 갱신부터 표시</div>`;
    return `
    <div class="card wide"><h2>축종별 농장수·사육두수 <span>${(F.updated||"").slice(0,10)} 기준</span></h2>
      <div class="tags">${order.map(s=>`<button type="button" class="${s===sp?"on":""}" data-fsp="${s}">${s}</button>`).join("")}</div>
      <div class="stats" style="grid-template-columns:repeat(3,1fr)">
        <div class="stat"><span class="sub">농장수</span><b>${nf(d.farms)}</b></div>
        <div class="stat"><span class="sub">사육두수</span><b>${nf(d.heads)}</b></div>
        <div class="stat"><span class="sub">농장당 평균</span><b>${nf(per,1)}</b></div></div>
      <div class="stats" style="grid-template-columns:repeat(2,1fr)">
        <div class="stat"><span class="sub">농장수 변화</span>${chg(d.farms,prev&&prev.farms)}</div>
        <div class="stat"><span class="sub">사육두수 변화</span>${chg(d.heads,prev&&prev.heads)}</div></div></div>
    <div class="card"><h2>시도별 분포 (${sp}) ${seg()}</h2>${tile(d.sido)}<div class="src">진할수록 많은 지역. 시도 단위 약식 지도입니다.</div></div>
    <div class="card"><h2>시도별 현황 (${sp})</h2><table><tr><th>시도</th><th>농장수</th><th>두수</th><th>두수 비중</th></tr>
      ${d.sido.slice(0,17).map(x=>`<tr><td>${x.name}</td><td>${nf(x.farms)}</td><td>${nf(x.heads)}</td><td>${(x.heads/tot*100).toFixed(1)}%</td></tr>`).join("")}</table></div>
    <div class="card wide"><h2>시군구 상위 15 (${sp}, 사육두수 기준)</h2><table><tr><th>지역</th><th>농장수</th><th>두수</th><th>농장당 평균</th></tr>
      ${d.sigungu_top.map(x=>`<tr><td>${x.name}</td><td>${nf(x.farms)}</td><td>${nf(x.heads)}</td><td>${x.farms?nf(x.heads/x.farms,1):"-"}</td></tr>`).join("")}</table></div>
    <div class="card wide"><div class="src" style="margin:0">출처: 농림축산식품부 사육규모별 농장 통계(축산물이력정보·방역정보 기반). 읍면동 단위 값을 시도·시군구로 합산했고, API 항목 '사육규모'(BRD_HEAD_QY)를 사육두수로 해석했습니다. 통계청 가축동향조사 등과 기준·시점이 달라 수치가 다를 수 있습니다. 이 API는 기준 시점을 제공하지 않아 월 1회 스냅샷을 저장해 변화를 계산합니다.</div></div>`;
  }

  const i=TABS.findIndex(t=>t[0]==="feed");
  TABS.splice(i<0?TABS.length:i,0,["farm","🏠","농장수",view]);

  fetch("data/farms.json?t="+Date.now()).then(r=>{if(!r.ok)throw 0;return r.json();})
    .then(j=>{F=j;if(S.tab==="farm")render();}).catch(()=>{bad=true;if(S.tab==="farm")render();});

  document.addEventListener("click",e=>{
    const a=e.target.closest("[data-fsp]"),b=e.target.closest("[data-fmode]");
    if(a){sp=a.dataset.fsp;}else if(b){mode=b.dataset.fmode;}else return;
    const y=scrollY;render();scrollTo(0,y);
  });
})();
