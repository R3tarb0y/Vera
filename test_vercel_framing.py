import io, os, unittest
from unittest.mock import patch
from api import index
import server

class Framing(unittest.TestCase):
    def test_post(self):
        def post(h):
            h._validate_host_header()
            self.assertFalse(h.headers.get('Transfer-Encoding'))
            self.assertEqual(h.headers.get_all('Content-Length'), ['2'])
            self.assertEqual(h.rfile.read(), b'{}')
            h.wfile.write(b'HTTP/1.1 200 OK\r\n\r\nOK')
        with patch.dict(os.environ, VERCEL='1', DATABASE_URL='unused'), patch.object(index,'_get_service',return_value=None), patch.object(server.Handler,'do_POST',post):
            for extra in [{'CONTENT_LENGTH':'2','HTTP_CONTENT_LENGTH':'2'}, {'HTTP_TRANSFER_ENCODING':'chunked'}, {'CONTENT_LENGTH':'2','HTTP_TRANSFER_ENCODING':'chunked'}, {'HTTP_CONTENT_LENGTH':'2'}]:
                env: dict = dict(REQUEST_METHOD='POST',HTTP_HOST='vera-orcin-alpha.vercel.app',PATH_INFO='/api/auth/login',**extra)
                env['wsgi.input']=io.BytesIO(b'{}')
                self.assertEqual(index.app(env,lambda s,h:None),[b'OK'])
            for extra in [{'CONTENT_LENGTH':'2','HTTP_CONTENT_LENGTH':'3'}, {'CONTENT_LENGTH':'-1'}, {'CONTENT_LENGTH':'4'}]:
                out=[]
                index.app({'wsgi.input':io.BytesIO(b'{}'),**extra},lambda s,h:out.append(s))
                self.assertTrue(out[0].startswith('400'))
