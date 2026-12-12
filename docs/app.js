(function(){
"use strict";
var PAGE=60, D=null, S={shows:{f:"all",q:"",p:0},missing:{f:"left",q:"",p:0},unmatched:{f:"all",q:"",p:0},review:{f:"all",q:"",p:0}};
var $=function(s){return document.querySelector(s)};
var esc=function(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]})};
var num=function(n){return Number(n||0).toLocaleString("ar-EG-u-nu-latn")};
var DONE={};try{DONE=JSON.parse(localStorage.getItem("tmdb_done_missing")||"{}")}catch(e){}
function saveDone(){try{localStorage.setItem("tmdb_done_missing",JSON.stringify(DONE))}catch(e){}}
function toast(t){var el=$("#toast");el.textContent=t;el.hidden=false;clearTimeout(toast.t);toast.t=setTimeout(function(){el.hidden=true},1400)}
function copy(t){
  if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(t).then(function(){toast("تم النسخ ✓")},fb)}else fb();
  function fb(){var a=document.createElement("textarea");a.value=t;document.body.appendChild(a);a.select();try{document.execCommand("copy");toast("تم النسخ ✓")}catch(e){}a.remove()}
}
function link(u,t,c){return u?'<a class="btn '+(c||"")+'" href="'+esc(u)+'" target="_blank" rel="noopener">'+t+'</a>':""}
function norm(s){return String(s||"").toLowerCase()}
function fmtTime(iso){try{return new Date(iso).toLocaleString("ar-SA",{timeZone:"Asia/Riyadh",dateStyle:"medium",timeStyle:"short"})}catch(e){return iso}}

function load(){
  return fetch("data.json?t="+Date.now(),{cache:"no-store"}).then(function(r){return r.json()}).then(function(d){D=d;renderAll()}).catch(function(e){$("#updated").textContent="تعذر تحميل البيانات"});
}
function renderAll(){
  var s=D.summary,q=s.queue;
  $("#updated").textContent=fmtTime(D.generated_at);
  var st=q.finished?'<span class="pill ok">اكتملت</span>':q.running?'<span class="pill ac">قيد التشغيل</span>':'<span class="pill warn">'+esc(q.state)+'</span>';
  $("#qstate").innerHTML=st;
  $("#pct").textContent=s.percent+"%";$("#pbar").style.width=Math.max(s.percent,0.4)+"%";
  var last=q.last?esc(q.last.episode)+" — "+fmtTime(q.last.at):"—";
  $("#pmeta").innerHTML='<span>المعبّأ: <b>'+num(s.episodes_filled)+'</b> من <b>'+num(s.episodes_total)+'</b></span><span>المتبقي: <b>'+num(s.episodes_remaining)+'</b></span><span>الوقت المتبقي التقريبي: <b>'+s.eta_hours+' ساعة</b> (~'+s.seconds_per_episode+' ثانية/حلقة)</span><span>الجاري: <b>'+esc(q.current_show||"—")+'</b></span><span>آخر حفظ: <b dir="ltr">'+last+'</b></span>'+(q.run_failed?'<span>أخطاء: <b>'+q.run_failed+'</b></span>':"");
  var k=[["ac",s.shows_matched,"الأعمال المطابقة (من "+num(s.shows_scanned)+")"],["ok",s.shows_done,"الأعمال المكتملة"],["ac",s.shows_in_progress,"قيد التعبئة"],["ok",s.episodes_filled,"حلقات معبّأة (بالطابور)"],["",s.episodes_already_filled_before,"معبّأة سابقًا"],["warn",s.missing_titles,"ناقصها اسم عربي"],["bad",s.shows_unmatched,"أعمال غير مطابقة"],["warn",s.episodes_needs_review,"حلقات للمراجعة"],["",s.specials_skipped,"حلقات خاصة/OVA متجاوزة"]];
  $("#kpis").innerHTML=k.map(function(x){return '<div class="kpi '+x[0]+'"><b>'+num(x[1])+'</b><span>'+x[2]+'</span></div>'}).join("");
  $("#c-missing").textContent=D.missing_titles.length;$("#c-unmatched").textContent=D.unmatched_shows.length;$("#c-review").textContent=D.needs_review_shows.length;
  renderTab("shows");renderTab("missing");renderTab("unmatched");renderTab("review");
}
function toolbar(t,chips,ph,extra){
  var s=S[t];
  return '<div class="tools"><input type="search" data-q="'+t+'" placeholder="'+ph+'" value="'+esc(s.q)+'"><div class="chips">'+chips.map(function(c){return '<button data-f="'+t+'" data-v="'+c[0]+'" class="'+(s.f===c[0]?"on":"")+'">'+c[1]+'</button>'}).join("")+'</div>'+(extra||"")+'</div>';
}
function pager(t,n){
  var pages=Math.max(1,Math.ceil(n/PAGE)),p=Math.min(S[t].p,pages-1);S[t].p=p;
  return '<div class="pager"><button data-pg="'+t+'" data-d="-1" '+(p<=0?"disabled":"")+'>السابق</button><span>'+(p+1)+' / '+pages+' ('+num(n)+')</span><button data-pg="'+t+'" data-d="1" '+(p>=pages-1?"disabled":"")+'>التالي</button></div>';
}
function slice(t,arr){var p=S[t].p;return arr.slice(p*PAGE,(p+1)*PAGE)}
var SL={done:["مكتمل","ok"],in_progress:["قيد التعبئة","ac"],pending:["بالانتظار",""]};

function renderTab(t){
  var el=$("#tab-"+t),focus=document.activeElement&&document.activeElement.getAttribute&&document.activeElement.getAttribute("data-q")===t;
  var s=S[t],q=norm(s.q),rows,html;
  if(t==="shows"){
    rows=D.shows.filter(function(x){return (s.f==="all"||x.status===s.f)&&(!q||norm(x.name+" "+x.en_title+" "+x.tmdb_tv).indexOf(q)>=0)});
    html=toolbar(t,[["all","الكل"],["done","مكتمل"],["in_progress","قيد التعبئة"],["pending","بالانتظار"]],"ابحث بالاسم أو رقم TMDB…")+(rows.length?'<div class="rows">'+slice(t,rows).map(function(x){
      var pc=x.total_to_fill?Math.round(100*x.done/x.total_to_fill):100,l=SL[x.status];
      return '<div class="row '+(x.status==="done"?"doneRow":"")+'"><div class="name">'+esc(x.name)+'<small>TMDB '+x.tmdb_tv+(x.needs_review?' · للمراجعة: '+x.needs_review:"")+'</small></div><div><div class="bar '+(x.status==="done"?"ok":"")+'"><i style="width:'+pc+'%"></i></div><small class="muted">'+num(x.done)+' / '+num(x.total_to_fill)+' حلقة ('+pc+'%) <span class="pill '+l[1]+'">'+l[0]+'</span></small></div><div class="acts">'+link(x.tmdb_url,"TMDB")+link(x.tmdb_edit_url,"تعديل")+link(x.cr_url,"كرانشي رول")+'</div></div>'}).join("")+'</div>'+pager(t,rows.length):'<div class="empty">لا توجد نتائج</div>');
  }else if(t==="missing"){
    var left=0,dn=0;D.missing_titles.forEach(function(x){DONE[x.tmdb_tv]?dn++:left++});
    rows=D.missing_titles.filter(function(x){
      var d=!!DONE[x.tmdb_tv];
      if(s.f==="left"&&d)return false;if(s.f==="done"&&!d)return false;if(s.f==="desc"&&!(x.cr_has_ar_desc||x.cr_ar_desc))return false;
      return !q||norm(x.en_title+" "+x.cr_ar_title+" "+x.tmdb_tv).indexOf(q)>=0});
    html='<div class="card" style="margin-bottom:10px">أعمال ينقصها الاسم العربي الرئيسي في TMDB. افتح «تعديل في TMDB» و«كرانشي رول» وانسخ الاسم/الوصف. علّم «تم ✓» بعد التعديل (يُحفظ في متصفحك فقط). <b>تم: '+num(dn)+'</b> · المتبقي: <b>'+num(left)+'</b></div>'+
      toolbar(t,[["left","المتبقية"],["done","تمت تعبئتها يدويًا"],["desc","لها وصف عربي في كرانشي"],["all","الكل"]],"ابحث بالاسم الإنجليزي أو العربي أو رقم TMDB…")+(rows.length?'<div class="rows">'+slice(t,rows).map(function(x){
      var d=!!DONE[x.tmdb_tv];
      return '<div class="row '+(d?"doneRow":"")+'"><div class="name">'+esc(x.en_title)+'<small>TMDB '+x.tmdb_tv+(x.year?' · '+x.year:"")+(x.cr_episodes?' · '+x.cr_episodes+' حلقة':"")+(x.cr_has_ar_desc?' · <span class="pill ok">وصف عربي</span>':"")+'</small>'+(x.cr_ar_title?'<small>الاسم في كرانشي: <b>'+esc(x.cr_ar_title)+'</b></small>':"")+'</div><div class="acts">'+link(x.tmdb_edit_url,"تعديل في TMDB","primary")+link(x.cr_url,"فتح في كرانشي رول")+(x.cr_ar_title?'<button data-copy="'+esc(x.cr_ar_title)+'">نسخ الاسم</button>':"")+(x.cr_ar_desc?'<button data-copy="'+esc(x.cr_ar_desc)+'">نسخ الوصف</button>':"")+'<button data-copy="'+esc(x.en_title)+'">نسخ الاسم الإنجليزي</button></div><label class="chk"><input type="checkbox" data-done="'+x.tmdb_tv+'" '+(d?"checked":"")+'> تم ✓</label></div>'}).join("")+'</div>'+pager(t,rows.length):'<div class="empty">لا توجد نتائج</div>');
  }else if(t==="unmatched"){
    rows=D.unmatched_shows.filter(function(x){return !q||norm(x.en_title+" "+x.cr_ar_title+" "+x.cr_series_id).indexOf(q)>=0});
    html='<div class="card" style="margin-bottom:10px">أعمال ما قدر السكربت يطابقها بثقة مع TMDB. ابحث عنها في TMDB، ثم أضف <code dir="ltr">"CR_ID": TMDB_ID</code> إلى <code dir="ltr">data/show_overrides.json</code>.</div>'+toolbar(t,[],"ابحث بالاسم أو معرّف كرانشي…")+(rows.length?'<div class="rows">'+slice(t,rows).map(function(x){
      return '<div class="row"><div class="name">'+esc(x.en_title)+'<small>'+(x.year||"")+' · '+(x.episodes||0)+' حلقة عربية'+(x.cr_ar_title?' · '+esc(x.cr_ar_title):"")+'</small><small class="copyline">'+esc(x.cr_series_id)+'</small></div><div class="acts">'+link(x.cr_url,"فتح في كرانشي","primary")+link(x.tmdb_search_url,"بحث في TMDB")+'<button data-copy="'+esc(x.cr_series_id)+'">نسخ معرّف كرانشي</button></div><span></span></div>'}).join("")+'</div>'+pager(t,rows.length):'<div class="empty">لا توجد نتائج</div>');
  }else{
    rows=D.needs_review_shows.filter(function(x){return !q||norm(x.name+" "+x.tmdb_tv).indexOf(q)>=0});
    html='<div class="card" style="margin-bottom:10px">أعمال فيها حلقات لم يتأكد السكربت من مطابقتها، فلا يلمسها. الإجمالي: <b>'+num(D.summary.episodes_needs_review)+'</b> حلقة.</div>'+toolbar(t,[],"ابحث بالاسم…")+(rows.length?'<div class="rows">'+slice(t,rows).map(function(x){
      return '<div class="row"><div class="name">'+esc(x.name)+'<small>TMDB '+x.tmdb_tv+'</small></div><div><span class="pill warn">'+num(x.count)+' حلقة للمراجعة</span></div><div class="acts">'+link(x.tmdb_url,"TMDB")+link(x.tmdb_edit_url,"تعديل")+link(x.cr_url,"كرانشي رول")+'</div></div>'}).join("")+'</div>'+pager(t,rows.length):'<div class="empty">لا توجد نتائج</div>');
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
document.addEventListener("change",function(e){
  var c=e.target;if(c.dataset&&c.dataset.done){if(c.checked)DONE[c.dataset.done]=1;else delete DONE[c.dataset.done];saveDone();renderTab("missing")}
});
var timer;
document.addEventListener("input",function(e){
  var t=e.target.dataset&&e.target.dataset.q;if(!t)return;
  clearTimeout(timer);var v=e.target.value;timer=setTimeout(function(){S[t].q=v;S[t].p=0;renderTab(t)},120);
});
load();setInterval(load,300000);
})();
