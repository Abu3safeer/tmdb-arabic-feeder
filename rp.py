import sys,json,re,requests
sys.path.insert(0,'.')
from sources.netflix import NetflixClient, season_list, UA, GRAPHQL, SEASONS_QID
ids=[81666165,70177057,83075543,80059132,70180387,82013700,70136120]
s=requests.Session(); 
for i in ids[:4]:
    for p in ('sa/title/%d','sa-en/title/%d','title/%d','gb/title/%d'):
        s=requests.Session()
        r=s.get('https://www.netflix.com/'+p%i,headers={'User-Agent':UA,'Accept-Language':'en'},timeout=30)
        m=re.findall(r'"country(?:Code)?"\s*:\s*"?([A-Z]{2})',r.text)
        print('PROBE page',i,p,r.status_code,r.url,len(r.text),'eps',r.text.count('data-uia="episode'),len(re.findall(r'"__typename":"Episode"',r.text)),set(m),sorted(c.name for c in s.cookies)[:9],flush=True)
for ctry in ('sa','us','gb'):
    c=NetflixClient(country=ctry)
    for w in (None,ids[0]):
        if w: c.warm(w)
        print('PROBE gql',ctry,w,[(i,len(season_list(c.seasons(i,'en-US')))) for i in ids],[len(c.show_text(i,'en-US')[1]) for i in ids],flush=True)
c=NetflixClient(country='sa')
print('PROBE raw',json.dumps(c.seasons(ids[0],'en-US'))[:500])
pay={"operationName":"PreviewModalEpisodeSelector","variables":{"seasonCount":100,"showId":ids[0],"locale":"en-US"},"extensions":{"persistedQuery":{"id":SEASONS_QID,"version":102}}}
r=c.session.post(GRAPHQL,json=pay,headers={"User-Agent":UA,"Content-Type":"application/json","Accept-Language":"en-US"}); print('PROBE resp',r.status_code,r.text[:700],dict(r.headers).get('X-Netflix.geo') )
print('PROBE ep',[len(c.season_episodes(x,'cs-CZ')) for x in (81666166,82070336,83075544)])
