import sys,json,re,requests,os
sys.path.insert(0,'.')
from sources.netflix import NetflixClient, season_list, UA
ids=[81666165,70177057,83075543,80059132,70180387,82013700,70136120,80057918,70155573,81788927]
r=requests.get('https://www.netflix.com/title/70177057',headers={'User-Agent':UA,'Accept-Language':'en'},timeout=30)
geo=requests.get('https://ipinfo.io/json',timeout=20).json()
c=NetflixClient()
print('PROBE',os.environ.get('K'),r.url,set(re.findall(r'"country(?:Code)?"\s*:\s*"?([A-Z]{2})',r.text)),geo.get('country'),geo.get('region'),[len(season_list(c.seasons(i,'en-US'))) for i in ids],flush=True)
good=len(season_list(c.seasons(70177057,'en-US')))>0
if good:
    from concurrent.futures import ThreadPoolExecutor
    cat=list(json.load(open('state/netflix_catalog.json'))['shows'])
    def f(i):
        try: return i,len(season_list(c.seasons(i,'en-US')))
        except Exception as e: return i,-1
    R=list(ThreadPoolExecutor(6).map(f,cat))
    json.dump(R,open('avail.json','w')); print('PROBE lucifer',[len(c.season_episodes(x['videoId'],'cs-CZ')) for x in season_list(c.seasons(80057918,'en-US'))]); print('PROBE avail',len(R),sum(n>0 for _,n in R),sum(n==0 for _,n in R),sum(n<0 for _,n in R))
