(function(){
"use strict";
var PAGE=60, D=null, S={shows:{f:"all",q:"",p:0},missing:{f:"left",q:"",p:0},unmatched:{f:"all",q:"",p:0},cr:{f:"all",q:"",p:0}};
var $=function(s){return document.querySelector(s)};
var esc=function(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]})};
var num=function(n){return Number(n||0).toLocaleString("ar-EG-u-nu-latn")};
var DONE={};try{DONE=JSON.parse(localStorage.getItem("tmdb_done_missing_netflix")||"{}")}catch(e){}
function saveDone(){try{localStorage.setItem("tmdb_done_missing_netflix",JSON.stringify(DONE))}catch(e){}}
function toast(t){var el=$("#toast");el.textContent=t;el.hidden=false;clearTimeout(toast.t);toast.t=setTimeout(function(){el.hidden=true},1400)}
function copy(t){
  if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(t).then(function(){toast("تم النسخ ✓")},fb)}else fb();
  function fb(){var a=document.createElement("textarea");a.value=t;document.body.appendChild(a);a.select();try{document.execCommand("copy");toast("تم النسخ ✓")}catch(e){}a.remove()}
}
function link(u,t,c){return u?'<a class="btn '+(c||"")+'" href="'+esc(u)+'" target="_blank" rel="noopener">'+t+'</a>':""}
function norm(s){return String(s||"").toLowerCase()}
function fmtTime(iso){try{return new Date(iso).toLocaleString("ar-SA",{timeZone:"Asia/Riyadh",dateStyle:"medium",timeStyle:"short"})}catch(e){return iso}}
var QS={not_started:"لم يبدأ بعد",queue_empty:"الطابور فارغ",dry_run:"تجربة"};
function load(){
  return fetch("netflix_data.json?t="+Date.now(),{cache:"no-store"}).then(function(r){return r.json()}).then(function(d){D=d;renderAll()}).catch(function(){$("#updated").textContent="تعذر تحميل البيانات"});
}
function renderAll(){
  var s=D.summary,q=s.queue;
  $("#updated").textContent=fmtTime(D.generated_at);
  $("#qstate").innerHTML=q.finished?'<span class="pill ok">اكتملت</span>':q.running?'<span class="pill ac">قيد التشغيل</span>':'<span class="pill warn">'+esc(QS[q.state]||q.state)+'</span>';
  $("#pct").textContent=s.percent+"%";$("#pbar").style.width=Math.max(s.percent,0.4)+"%";
  var last=q.last?esc(q.last.episode)+" — "+fmtTime(q.last.at):"—";
  $("#pmeta").innerHTML='<span>المعبّأ: <b>'+num(s.episodes_filled)+'</b> من <b>'+num(s.episodes_total)+'</b></span><span>المتبقي: <b>'+num(s.episodes_remaining)+'</b></span><span>الوقت المتبقي التقريبي: <b>'+s.eta_hours+' ساعة</b> (~'+s.seconds_per_episode+' ثانية/حلقة)</span><span>الجاري: <b>'+esc(q.current_show||"—")+'</b></span><span>آخر حفظ: <b dir="ltr">'+last+'</b></span>'+(q.run_failed?'<span>أخطاء: <b>'+q.run_failed+'</b></span>':"");
  var k=[["",s.catalog_shows,"مسلسلات نتفلكس المكتشفة"],["ac",s.shows_matched,"طوبقت مع TMDB"],["ok",s.shows_queued,"أعمال في الطابور"],["ok",s.shows_done,"أعمال مكتملة"],["ok",s.episodes_filled,"حلقات معبّأة"],["",s.episodes_already_on_tmdb,"مترجمة مسبقًا في TMDB"],["ac",s.shows_crunchyroll_priority,"متروكة لكرانشي رول"],["warn",s.missing_titles,"ناقصها اسم عربي"],["bad",s.shows_unmatched,"غير مطابقة"],["",s.shows_no_arabic,"بدون نص عربي"]];
  $("#kpis").innerHTML=k.map(function(x){return '<div class="kpi '+x[0]+'"><b>'+num(x[1])+'</b><span>'+x[2]+'</span></div>'}).join("");
  $("#c-missing").textContent=D.missing_titles.length;$("#c-unmatched").textContent=D.unmatched_shows.length;$("#c-cr").textContent=D.crunchyroll_priority.length;
  ["shows","missing","unmatched","cr"].forEach(renderTab);
}
function toolbar(t,chips,ph){
  var s=S[t];
  return '<div class="tools"><input type="search" data-q="'+t+'" placeholder="'+ph+'" value="'+esc(s.q)+'"><div class="chips">'+chips.map(function(c){return '<button data-f="'+t+'" data-v="'+c[0]+'" class="'+(s.f===c[0]?"on":"")+'">'+c[1]+'</button>'}).join("")+'</div></div>';
}
function pager(t,n){
  var pages=Math.max(1,Math.ceil(n/PAGE)),p=Math.min(S[t].p,pages-1);S[t].p=p;
  return '<div class="pager"><button data-pg="'+t+'" data-d="-1" '+(p<=0?"disabled":"")+'>السابق</button><span>'+(p+1)+' / '+pages+' ('+num(n)+')</span><button data-pg="'+t+'" data-d="1" '+(p>=pages-1?"disabled":"")+'>التالي</button></div>';
}
function slice(t,arr){var p=S[t].p;return arr.slice(p*PAGE,(p+1)*PAGE)}
var SL={done:["مكتمل","ok"],in_progress:["قيد التعبئة","ac"],pending:["بالانتظار",""]};
var EMPTY='<div class="empty">لا توجد نتائج</div>';
function renderTab(t){
  var el=$("#tab-"+t),focus=document.activeElement&&document.activeElement.getAttribute&&document.activeElement.getAttribute("data-q")===t;
  var s=S[t],q=norm(s.q),rows,html;
  if(t==="shows"){
    rows=D.shows.filter(function(x){return (s.f==="all"||x.status===s.f)&&(!q||norm(x.name+" "+x.en_title+" "+x.ar_title+" "+x.tmdb_tv+" "+x.netflix_id+" "+x.genres.join(" ")).indexOf(q)>=0)});
    html=toolbar(t,[["all","الكل"],["done","مكتمل"],["in_progress","قيد التعبئة"],["pending","بالانتظار"]],"ابحث بالاسم أو النوع أو رقم TMDB/نتفلكس…")+(rows.length?'<div class="rows">'+slice(t,rows).map(function(x){
      var pc=x.total_to_fill?Math.round(100*x.done/x.total_to_fill):100,l=SL[x.status];
      return '<div class="row '+(x.status==="done"?"doneRow":"")+'"><div class="name">'+esc(x.name)+(x.ar_title&&x.ar_title!==x.name?'<small>'+esc(x.ar_title)+'</small>':"")+'<small>TMDB '+x.tmdb_tv+(x.genres.length?' · '+esc(x.genres.slice(0,3).join("، ")):"")+(x.failed?' · فشل: '+x.failed:"")+'</small></div><div><div class="bar '+(x.status==="done"?"ok":"")+'"><i style="width:'+pc+'%"></i></div><small class="muted">'+num(x.done)+' / '+num(x.total_to_fill)+' حلقة ('+pc+'%) <span class="pill '+l[1]+'">'+l[0]+'</span></small></div><div class="acts">'+link(x.tmdb_url,"TMDB")+link(x.tmdb_edit_url,"تعديل")+link(x.nf_url,"نتفلكس")+'</div></div>'}).join("")+'</div>'+pager(t,rows.length):EMPTY);
  }else if(t==="missing"){
    var left=0,dn=0;D.missing_titles.forEach(function(x){DONE[x.tmdb_tv]?dn++:left++});
    rows=D.missing_titles.filter(function(x){var d=!!DONE[x.tmdb_tv];if(s.f==="left"&&d)return false;if(s.f==="done"&&!d)return false;return !q||norm(x.en_title+" "+x.nf_ar_title+" "+x.tmdb_tv).indexOf(q)>=0});
    html='<div class="card" style="margin-bottom:10px">أعمال نتفلكس ينقصها الاسم/الوصف العربي الرئيسي في TMDB (مرتبة حسب الشهرة). علّم «تم ✓» بعد التعديل (يُحفظ في متصفحك فقط). <b>تم: '+num(dn)+'</b> · المتبقي: <b>'+num(left)+'</b></div>'+
      toolbar(t,[["left","المتبقية"],["done","تمت تعبئتها يدويًا"],["all","الكل"]],"ابحث بالاسم أو رقم TMDB…")+(rows.length?'<div class="rows">'+slice(t,rows).map(function(x){
      var d=!!DONE[x.tmdb_tv],miss=x.missing.map(function(m){return m==="name"?"الاسم":"الوصف"}).join(" + ");
      return '<div class="row '+(d?"doneRow":"")+'"><div class="name">'+esc(x.en_title)+'<small>TMDB '+x.tmdb_tv+' · ينقصه: '+miss+'</small>'+(x.nf_ar_title?'<small>الاسم في نتفلكس: <b>'+esc(x.nf_ar_title)+'</b></small>':"")+'</div><div class="acts">'+link(x.tmdb_edit_url,"تعديل في TMDB","primary")+link(x.nf_url,"فتح في نتفلكس")+(x.nf_ar_title?'<button data-copy="'+esc(x.nf_ar_title)+'">نسخ الاسم</button>':"")+'</div><label class="chk"><input type="checkbox" data-done="'+x.tmdb_tv+'" '+(d?"checked":"")+'> تم ✓</label></div>'}).join("")+'</div>'+pager(t,rows.length):EMPTY);
  }else if(t==="unmatched"){
    rows=D.unmatched_shows.filter(function(x){return !q||norm(x.en_title+" "+x.netflix_id).indexOf(q)>=0});
    html='<div class="card" style="margin-bottom:10px">مسلسلات ما قدر السكربت يطابقها بثقة مع TMDB (لم يتأكد من الحلقات)، فلا تُلمس.</div>'+toolbar(t,[],"ابحث بالاسم أو رقم نتفلكس…")+(rows.length?'<div class="rows">'+slice(t,rows).map(function(x){
      return '<div class="row"><div class="name">'+esc(x.en_title||x.netflix_id)+'<small>'+num(x.episodes)+' حلقة في نتفلكس · '+esc(x.netflix_id)+'</small><small class="copyline">'+esc(x.reason)+'</small></div><div class="acts">'+link(x.nf_url,"فتح في نتفلكس","primary")+link(x.tmdb_search_url,"بحث في TMDB")+'</div><span></span></div>'}).join("")+'</div>'+pager(t,rows.length):EMPTY);
  }else{
    rows=D.crunchyroll_priority.filter(function(x){return !q||norm(x.name+" "+x.tmdb_tv).indexOf(q)>=0});
    html='<div class="card" style="margin-bottom:10px">أعمال موجودة في نتفلكس وكرانشي رول معًا: تُركت بالكامل لكرانشي رول (وصفه أفضل)، ونتفلكس لا يلمسها.</div>'+toolbar(t,[],"ابحث بالاسم…")+(rows.length?'<div class="rows">'+slice(t,rows).map(function(x){
      return '<div class="row"><div class="name">'+esc(x.name)+'<small>TMDB '+x.tmdb_tv+'</small></div><div><span class="pill ac">كرانشي رول</span></div><div class="acts">'+link("https://www.themoviedb.org/tv/"+x.tmdb_tv,"TMDB")+link("https://www.netflix.com/sa/title/"+x.netflix_id,"نتفلكس")+'</div></div>'}).join("")+'</div>'+pager(t,rows.length):EMPTY);
  }
  el.innerHTML=html;
  if(focus){var i=el.querySelector("[data-q]");if(i){i.focus();i.setSelectionRange(i.value.length,i.value.length)}}
}
document.addEventListener("click",function(e){
  var b=e.target.closest("button");if(!b)return;
  if(b.id==="refresh"){load();return}
  if(b.dataset.tab){document.querySelectorAll(".tabs button").forEach(function(x){x.classList.toggle("on",x===b)});document.querySelectorAll(".tab").forEach(function(x){x.hidden=x.id!=="tab-"+b.dataset.tab});return}
  if(b.dataset.copy!=null){copy(b.dataset.copy);return}
  if(b.dataset.f){S[b.dataset.f].f=b.dataset.v;S[b.dataset.f].p=0;renderTab(b.dataset.f);return}
  if(b.dataset.pg){S[b.dataset.pg].p+=Number(b.dataset.d);renderTab(b.dataset.pg);window.scrollTo({top:$(".tabs").offsetTop-10});return}
});
document.addEventListener("change",function(e){var c=e.target;if(c.dataset&&c.dataset.done){if(c.checked)DONE[c.dataset.done]=1;else delete DONE[c.dataset.done];saveDone();renderTab("missing")}});
var timer;
document.addEventListener("input",function(e){var t=e.target.dataset&&e.target.dataset.q;if(!t)return;clearTimeout(timer);var v=e.target.value;timer=setTimeout(function(){S[t].q=v;S[t].p=0;renderTab(t)},120)});
load();setInterval(load,300000);
})();
