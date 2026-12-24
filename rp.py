import sys,json,re,requests,os
sys.path.insert(0,'.')
from sources.netflix import NetflixClient, season_list
ids=[70177057,83075543,80059132,70180387,82013700,80057918]
ip=requests.get('https://ipinfo.io/json',timeout=20).json(); print('PROBE',os.environ['K'],ip.get('region'),ip.get('org'),flush=True)
for n in range(8):
    c=NetflixClient()
    print('PROBE',os.environ['K'],'session',n,[len(season_list(c.seasons(i,'en-US'))) for i in ids],flush=True)
c=NetflixClient(); c._warmed=True
print('PROBE',os.environ['K'],'no cookies',[len(season_list(c.seasons(i,'en-US'))) for i in ids],flush=True)
