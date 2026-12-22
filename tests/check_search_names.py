import tempfile,os
from app.services import catalog_service as c
from app.db import init_db
with tempfile.TemporaryDirectory() as tmp:
 os.environ['GUNPLA_DB_PATH']=tmp+'/test.db'
 init_db()
 c.seed_catalog_if_needed()
 c.seed_catalog_if_needed()
 allkits=c.list_kits()
 for k in allkits:
    terms=c.search_terms(k,'xianyu')
    if k['id'] in [99,104,107,113,131,147,241,948,952,918]:print(k['name_zh'],terms[:3])
    assert terms
    if k['id']==113:
        for t in ['MG AGE-2 双枪型','MG AGE2双炮型','MG AGE2双枪']:
            assert not c.title_error(k,t,t),t
        assert c.title_error(k,'MG AGE2标准型','MG AGE2标准型')
 for q in ['双炮型','双枪型']:
    assert 113 in [k['id'] for k in c.list_kits(q=q)]
 print(len(allkits),sum(len(c.search_terms(k,'xianyu'))>1 for k in allkits))
 print([c.search_term(k,'xianyu') for k in allkits if c._SERIAL.search(c.search_term(k,'xianyu'))][:10])
