import os
import unittest
from unittest.mock import patch
import server
import pg_adapter


class CloudTests(unittest.TestCase):
    def test_cloud_constructor_does_not_run_maintenance(self):
        with patch.object(server.WorkspaceService, '_connect', side_effect=AssertionError('database access during startup')):
            server.WorkspaceService(server.Config.defaults(cloud_mode=True, database_url='not-used'))

    def test_percent(self):
        sql = "SELECT 'W%', ?, 5 % 2, 'literal %s', '?'"
        self.assertEqual(pg_adapter.translate_sql(sql), "SELECT 'W%%', %s, 5 %% 2, 'literal %%s', '?'")

    def test_no_fallback(self):
        with self.assertRaises(RuntimeError):
            server.WorkspaceService(server.Config.defaults(cloud_mode=True, database_url=None))

@unittest.skipUnless(os.environ.get('VERA_TEST_PG') == 'disposable', 'requires pg_virtualenv')
class PgSummary(unittest.TestCase):
    def test_volume(self):
        import time
        self.assertEqual(os.environ['PGHOST'], 'localhost')
        cfg = server.Config.defaults(cloud_mode=True, database_url='dbname=postgres')
        svc = server.WorkspaceService(cfg)
        from cloud_maintenance import maintain
        maintain(svc, 'schema')
        with self.assertRaises(ValueError):
            maintain(svc, 'af', 'missing')
        c = svc._connect()
        try:
            c.execute("INSERT INTO projects(id,name,created_at,updated_at) SELECT 'p'||i,'Test '||i,'x','x' FROM generate_series(1,24) i")
            c.execute("""INSERT INTO items(id,project_id,status,created_at)
                SELECT 'i'||i,'p'||(1+mod(i-1,11)),
                CASE WHEN i=1 THEN 'rejected' WHEN i=12 THEN 'confirmed' ELSE 'candidate' END,'x'
                FROM generate_series(1,287) i""")
            c.execute("""INSERT INTO documents(id,project_id,name,path,created_at)
                SELECT 'd'||i,'p1','test','local','x' FROM generate_series(1,52) i""")
            c.execute("""INSERT INTO issues(id,project_id,title,extra,created_at,updated_at) VALUES
                ('a','p1','note','{"advisory":true}','x','x'),('b','p1','block','{}','x','x'),('g',NULL,'global','{}','x','x')""")
            c.commit()
            self.assertEqual(c.execute("SELECT 'W%', ?, 5 % 2, 'literal %s', '?'", ('a',)).fetchone()[0], 'W%')
        finally:
            c.close()
        original = pg_adapter.PgCursor.execute
        calls = []
        def count(cur, sql, params=()):
            calls.append(sql)
            return original(cur, sql, params)
        start = time.monotonic()
        with patch.object(pg_adapter.PgCursor, 'execute', count):
            result = svc.list_projects()
        print('list SQL calls',len(calls),'elapsed',round(time.monotonic()-start,4))
        self.assertLessEqual(len(calls), 3)
        rows = result['projects']
        self.assertEqual((len(rows), sum(p['item_count'] for p in rows),len(result['global_issues'])),(24,287,1))
        self.assertEqual(sum(p['candidate_count'] for p in rows),285)
        first = next(p for p in rows if p["id"] == "p1")
        self.assertEqual((first['document_count'],first['confirmed_count'],first['blocking_issue_count'],first['advisory_issue_count']),(52,1,1,1))
        self.assertEqual(rows[0]['item_count'],0)
        self.assertEqual(first['pricing']['status'],'deferred')
        self.assertIsNone(first['pricing']['total_price'])
        self.assertIn('review',svc.get_project('p1'))
        c = svc._connect()
        try:
            c.execute("UPDATE items SET code='D1',quantity=2 WHERE id='i1'")
            c.execute("UPDATE items SET code='W1',quantity=50 WHERE id='i12'")
            svc._refresh_af_issue(c, 'p1', {'quantity': 2}, {}, 'now')
            self.assertIsNone(c.execute("SELECT id FROM issues WHERE code='af_scope_review'").fetchone())
            svc._refresh_af_issue(c, 'p1', {'quantity': 3}, {}, 'now')
            self.assertEqual(c.execute("SELECT count(*) FROM issues WHERE code='af_scope_review'").fetchone()[0], 1)
        finally:
            c.rollback()
            c.close()
        import io, json, secrets
        from api import index
        secret = secrets.token_urlsafe(24)
        svc.setup_master('test.master', secret, allow_cloud=True)
        session = svc.login('test.master', secret)
        env = dict(REQUEST_METHOD='GET', HTTP_HOST='vera-orcin-alpha.vercel.app', PATH_INFO='/api/projects',
                   HTTP_COOKIE=server.auth_module.SESSION_COOKIE+'='+session['token'])
        status = []
        env['wsgi.input'] = io.BytesIO()
        with patch.dict(os.environ, VERCEL='1', DATABASE_URL=cfg.database_url), patch.object(index, '_service', None):
            body = b''.join(index.app(env, lambda s,h:status.append(s)))
        self.assertTrue(status[0].startswith('200'), status)
        self.assertEqual(json.loads(body)['count'], 24)
