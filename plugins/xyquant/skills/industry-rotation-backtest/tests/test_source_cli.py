import json
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from rotation_source import workbook_source, settings, SafeRedirect


class SourceTests(unittest.TestCase):
    def test_local_config_relative_and_no_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'data.xlsx'
            with zipfile.ZipFile(path,'w') as z:
                z.writestr('xl/workbook.xml','<workbook/>')
            cfg=Path(tmp)/'source.json'
            cfg.write_text(json.dumps({'source':'data.xlsx'}),encoding='utf-8')
            with patch.dict(os.environ,{},clear=True):
                with workbook_source(config=cfg) as (actual,info):
                    self.assertEqual(actual,path.resolve())
                    self.assertEqual(info['kind'],'local')
                path.write_text('partial save',encoding='utf-8')
                with self.assertRaisesRegex(ValueError,'完整xlsx'):
                    with workbook_source(config=cfg):
                        pass

    def test_environment_and_argument_precedence(self):
        with patch.dict(os.environ,{'ROTATION_SOURCE':'env.xlsx'},clear=True):
            self.assertEqual(settings('arg.xlsx')[0],'arg.xlsx')
            self.assertEqual(settings()[0],'env.xlsx')

    def test_no_credential_echo_or_http(self):
        for url in ['http://example.com/data.xlsx','https://secret:password@example.com/data.xlsx']:
            with self.assertRaises(ValueError) as c:
                with workbook_source(url):
                    pass
            self.assertNotIn('password',str(c.exception))

    def test_authenticated_cross_origin_redirect(self):
        from urllib.request import Request
        req=Request('https://a.example.com/data.xlsx',headers={'Authorization':'secret'})
        req._credential_headers=True
        with self.assertRaisesRegex(ValueError,'跨站'):
            SafeRedirect().redirect_request(req,None,302,'',{},'https://b.example.com/data.xlsx')

    def test_cloud_download_removes_signature_from_provenance(self):
        blob=io.BytesIO()
        with zipfile.ZipFile(blob,'w') as z:
            z.writestr('xl/workbook.xml','<workbook/>')
        with tempfile.TemporaryDirectory() as tmp:
            cfg=Path(tmp)/'source.json'
            cfg.write_text(json.dumps({'source':'https://data.example.com/file.xlsx?signature=hidden',
                                       'headers_env':{'Authorization':'TEST_AUTH'}}),encoding='utf-8')
            response=io.BytesIO(blob.getvalue())
            with patch.dict(os.environ,{'TEST_AUTH':'Bearer private-token'},clear=True), patch('rotation_source.build_opener') as opener:
                opener.return_value.open.return_value=response
                with workbook_source(config=cfg) as (path,provenance):
                    self.assertTrue(zipfile.is_zipfile(path))
                    self.assertEqual(provenance['location'],'https://data.example.com/file.xlsx')
                    self.assertNotIn('private-token',json.dumps(provenance))
                self.assertFalse(path.exists())


class ClientTests(unittest.TestCase):
    def test_availability_must_be_explicit_and_name_mapping(self):
        import pandas as pd
        from rotation import client_data
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'client.csv'
            pd.DataFrame([{'date':'2026-01-02','industry':'电子','factor':'F','value':1}]).to_csv(p,index=False)
            args=SimpleNamespace(client_factors=str(p),client_sheet=None,client_layout='long',client_factor=None,
                                 client_column_map=None,date_is_available=False)
            data=SimpleNamespace(signals=pd.DataFrame({'行业代码':['801080.SI'],'行业名称':['电子']}),
                                 prices=pd.DataFrame(columns=['801080.SI']))
            with self.assertRaisesRegex(ValueError,'available_date'):
                client_data(args,data)
            args.date_is_available=True
            frame,source=client_data(args,data)
            self.assertEqual(frame.iloc[0]['industry'],'801080.SI')
            self.assertEqual(frame.iloc[0]['date'],frame.iloc[0]['available_date'])
            self.assertEqual(source['records'],1)


if __name__=='__main__':
    unittest.main()
