import unittest

class LocalControlTests(unittest.TestCase):
    def test_summary_never_returns_spoken_words_filenames_or_arbitrary_server_strings(self):
        from scripts import qilun_local_agent as m
        marker='SYNTHETIC_PRIVATE';record={'id':'2'*32,'job_id':'3'*32,'name':marker,'state':'transcribing','done':3,'total':7,'phase':marker,'error':marker,'title':marker}
        out=m.status_rows({'projects':[record,dict(record,id=marker,state=marker)]})
        self.assertNotIn(marker,str(out));self.assertEqual(out,[{'project':'2'*32,'job':'3'*32,'state':'transcribing','done':3,'total':7}])
    def test_agent_revision_can_only_request_bounded_operations_and_never_export(self):
        from scripts import qilun_local_agent as m
        calls=[]
        def api(path,body):
            calls.append((path,body));return {'job':{'id':'b'*32,'status':'queued','instruction':'SYNTHETIC_PRIVATE'}}
        out=m.adjust(api,'1'*32,'2'*32,'T03',1,'speaker')
        self.assertEqual(out,{'job':'b'*32,'state':'queued'})
        self.assertTrue(calls[0][0].endswith('/T03/feedback'))
        for item in (('../bad','pauses'),('T03','export'),('T03','/bin/foo')):
            with self.assertRaises(ValueError):m.adjust(api,'1'*32,'2'*32,item[0],1,item[1])
        self.assertEqual(len(calls),1)
