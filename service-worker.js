const CACHE='butterfly-1.1.2-202612301553';
const CORE=['./','./offline.html','./manifest.webmanifest','./icon-192.png','./icon-512.png','./leadership/','./leads/',
  './assets/app.css?v=1.1.2','./assets/app.js?v=1.1.2','./assets/leadership.js?v=1.1.2','./assets/fonts/inter.woff2','./assets/fonts/source-serif.woff2',
  './leadership/weekly.json','./leadership/monthly.json','./leadership/manifest.json','./leadership/weekly-report.html','./leadership/monthly-report.html'];
self.addEventListener('install',e=>{e.waitUntil(caches.open(CACHE).then(c=>Promise.allSettled(CORE.map(u=>c.add(u)))).then(()=>self.skipWaiting()))});
self.addEventListener('activate',e=>{e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(x=>x.startsWith('butterfly-')&&x!==CACHE).map(x=>caches.delete(x)))).then(()=>self.clients.claim()))});
self.addEventListener('fetch',e=>{
  if(e.request.method!=='GET'||new URL(e.request.url).origin!==location.origin)return;
  e.respondWith(fetch(e.request).then(r=>{
    if(r.ok){const copy=r.clone();caches.open(CACHE).then(c=>c.put(e.request,copy));}
    return r;
  }).catch(async()=>{
    const hit=await caches.match(e.request,{ignoreSearch:true});
    if(hit)return hit;
    if(e.request.mode==='navigate')return caches.match('./offline.html');
    return Response.error();
  }));
});
