
from core.utf8_io import run_utf8
import copy
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import unittest
import zipfile
import tempfile
from html.parser import HTMLParser
from unittest.mock import patch

from services.model_router import ModelRouter, Response
from services.model_router.console import make_demo_router
from services.model_router.__main__ import RouterHandler
from tests.test_v23_http import serve
import tests.test_v23_router as fixture
from scripts.build_distribution import build_wheel

ROOT = Path(__file__).resolve().parents[1]


class ConsoleManagementTests(unittest.TestCase):
    make = fixture.RouterTests.make

    def test_session_returns_authorized_scopes_without_secrets_or_config(self):
        router, transport, secrets = self.make()
        result = router.dispatch('GET', '/router/v1/session', fixture.HEADERS)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.body['scopes'], [fixture.SCOPE])
        encoded = json.dumps(result.body)
        self.assertNotIn('router-test-token', encoded)
        self.assertNotIn('secretRef', encoded)
        self.assertEqual(result.body['persistence'], 'memory')
        self.assertEqual(transport.calls, [])
        self.assertEqual(secrets.lookups, [])

    def test_non_admin_cannot_open_management_session_or_switch(self):
        cfg = fixture.config(); cfg['credentials'][0]['roles'] = []
        router, _, _ = self.make(cfg)
        self.assertEqual(router.dispatch('GET', '/router/v1/session', fixture.HEADERS).status, 403)
        self.assertEqual(router.dispatch('GET', '/router/v1/routes', fixture.HEADERS).status, 403)

    def test_switch_revisions_preserves_profiles_and_affects_subsequent_fake_requests(self):
        snapshots = []
        router, transport, _ = self.make(fixture.config(secondary=fixture.OPENAI),
            replies=[Response(200, body=fixture.reply()), Response(200, body=fixture.reply())],
            config_sink=lambda value: snapshots.append(value))
        before = copy.deepcopy(router._profiles)
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request()).status, 200)
        response = router.dispatch('POST', '/router/v1/routes/model/activate',
            {**fixture.HEADERS, 'If-Match': '1'}, {'profileId': 'second'})
        self.assertEqual(response.status, 200, response.body)
        self.assertEqual(response.body['candidates'], ['second'])
        self.assertEqual(response.body['revision'], 2)
        self.assertEqual(router._profiles, before)
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(router.dispatch('POST', '/v1/chat/completions', fixture.HEADERS, fixture.request()).status, 200)
        self.assertEqual([call['profile']['id'] for call in transport.calls], ['first', 'second'])
        self.assertEqual(router.dispatch('POST', '/router/v1/routes/model/activate',
            {**fixture.HEADERS, 'If-Match': '1'}, {'profileId': 'first'}).status, 409)

    def test_keep_fallbacks_and_disabled_or_missing_mapping_rejected(self):
        router, _, _ = self.make(fixture.config(secondary=fixture.OPENAI))
        response = router.dispatch('POST', '/router/v1/routes/model/activate',
            {**fixture.HEADERS, 'If-Match': '1'}, {'profileId': 'second', 'keepFallbacks': True})
        self.assertEqual(response.body['candidates'], ['second', 'first'])
        self.assertEqual(response.body['maxAttempts'], 2)
        cfg = copy.deepcopy(router._config); cfg['profiles'][0]['enabled'] = False; router.configure(cfg)
        response = router.dispatch('POST', '/router/v1/routes/model/activate',
            {**fixture.HEADERS, 'If-Match': '2'}, {'profileId': 'first'})
        self.assertEqual(response.status, 409)
        self.assertEqual(router._routes['model']['revision'], 2)

    def test_shared_route_cannot_be_changed_by_single_scope_admin(self):
        cfg = fixture.config(secondary=fixture.OPENAI)
        other = {**fixture.SCOPE, 'namespace': 'other'}
        cfg['profiles'][0]['allowedScopes'].append(other)
        router, _, _ = self.make(cfg)
        response = router.dispatch('GET', '/router/v1/routes', fixture.HEADERS)
        self.assertEqual(response.body['data'], [])
        self.assertEqual(router.dispatch('POST', '/router/v1/routes/model/activate',
            {**fixture.HEADERS, 'If-Match': '1'}, {'profileId': 'second'}).status, 404)

    def test_target_must_cover_all_shared_route_scopes(self):
        cfg = fixture.config(secondary=fixture.OPENAI)
        other = {**fixture.SCOPE, 'namespace': 'other'}
        cfg['profiles'][0]['allowedScopes'].append(other)
        cfg['credentials'][0]['scopes'].append(other)
        router, _, _ = self.make(cfg)
        response = router.dispatch('POST', '/router/v1/routes/model/activate',
            {**fixture.HEADERS, 'X-Router-Scope': json.dumps(fixture.SCOPE), 'If-Match': '1'}, {'profileId': 'second'})
        self.assertEqual(response.status, 403)
        self.assertEqual(router._routes['model']['revision'], 1)

    def test_config_validation_is_non_mutating_and_does_not_use_network_or_secrets(self):
        snapshots = []
        router, transport, secrets = self.make(config_sink=snapshots.append)
        profile = fixture.profile('new'); profile['displayName'] = '合成模型'; profile['notes'] = '<script>not executed</script>'
        before = copy.deepcopy(router._config)
        result = router.dispatch('POST', '/router/v1/validate-profile', fixture.HEADERS, profile)
        self.assertEqual(result.status, 200, result.body)
        self.assertEqual(result.body, {'valid': True, 'networkUsed': False, 'generationCheck': 'not_performed', 'persisted': False})
        self.assertEqual(router._config, before)
        self.assertEqual(snapshots + transport.calls + secrets.lookups, [])
        self.assertEqual(router.dispatch('POST', '/router/v1/profiles', fixture.HEADERS, profile).status, 201)
        profile['baseUrl'] = 'https://user:secret@first.example'
        self.assertEqual(router.dispatch('POST', '/router/v1/validate-profile', fixture.HEADERS, profile).status, 400)

    def test_persistence_failure_does_not_switch_route(self):
        def fail(value): raise OSError('synthetic failure')
        router, _, _ = self.make(fixture.config(secondary=fixture.OPENAI), config_sink=fail)
        result = router.dispatch('POST', '/router/v1/routes/model/activate',
            {**fixture.HEADERS, 'If-Match': '1'}, {'profileId': 'second'})
        self.assertEqual(result.status, 503)
        self.assertEqual(router._routes['model']['candidates'], ['first', 'second'])
        self.assertEqual(router._routes['model']['revision'], 1)

    def test_editing_cannot_remove_model_mapping_still_used_by_a_route(self):
        router, _, _ = self.make()
        updated = fixture.profile('first'); updated['revision'] = 2
        updated['modelMap'] = {'unused': updated['modelMap']['model']}
        response = router.dispatch('PUT', '/router/v1/profiles/first',
            {**fixture.HEADERS, 'If-Match': '1'}, updated)
        self.assertEqual(response.status, 409)
        self.assertEqual(router._profiles['first']['revision'], 1)
        self.assertEqual(router.dispatch('POST', '/router/v1/validate-profile', fixture.HEADERS, updated).status, 409)


class ConsoleHTTPTests(unittest.TestCase):
    def setUp(self):
        self.router = make_demo_router()
        self.addCleanup(self.router.close)
        self.server = serve(self, RouterHandler, router=self.router)

    def call(self, method, path, body=None, **headers):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            connection.request(method, path, json.dumps(body) if body is not None else None, headers)
            result = connection.getresponse()
            return result.status, dict(result.getheaders()), result.read()
        finally:
            connection.close()

    def test_real_http_assets_csp_and_demo_bootstrap(self):
        for path in ('/manage/', '/manage/style.css', '/manage/app.mjs', '/manage/model.mjs'):
            with self.subTest(path=path):
                status, headers, body = self.call('GET', path)
                self.assertEqual(status, 200)
                self.assertTrue(body)
                self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
                self.assertNotIn('unsafe-inline', headers['Content-Security-Policy'])
                self.assertNotIn(self.router.demo_token.encode(), body)
        status, _, raw = self.call('GET', '/router/v1/ui-bootstrap')
        self.assertTrue(json.loads(raw)['demo'])
        self.assertEqual(json.loads(raw)['token'], self.router.demo_token)

    def test_path_traversal_foreign_origin_and_cross_site_mutation_rejected(self):
        self.assertEqual(self.call('GET', '/manage/../../pyproject.toml')[0], 404)
        self.assertEqual(self.call('GET', '/manage/', Origin='https://other.invalid')[0], 403)
        self.assertEqual(self.call('GET', '/manage/', Host='other.invalid')[0], 403)
        self.assertEqual(self.call('POST', '/router/v1/routes/chat-default/activate', {'profileId': 'cloud-compatible'},
            Authorization='Bearer '+self.router.demo_token, Origin='https://other.invalid', **{'If-Match': '1'})[0], 403)
        self.assertEqual(self.router._routes['chat-default']['revision'], 1)

    def test_management_session_and_activation_work_over_real_loopback_http(self):
        headers = {'Authorization': 'Bearer '+self.router.demo_token}
        status, _, body = self.call('GET', '/router/v1/session', **headers)
        self.assertEqual(status, 200)
        scope = json.loads(body)['scopes'][0]
        headers['X-Router-Scope'] = json.dumps(scope)
        status, _, body = self.call('POST', '/router/v1/routes/chat-default/activate', {'profileId': 'cloud-compatible'},
            **{**headers, 'If-Match': '1'})
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)['candidates'], ['cloud-compatible'])
        self.assertEqual(self.router.ledger.rows(), [])

    def test_demo_never_reads_environment_secrets_or_forwards_a_provider_request(self):
        with patch('os.environ.get', side_effect=AssertionError('real environment read')):
            self.assertEqual(self.router.secrets.resolve('env://REAL_KEY'), 'synthetic-not-a-provider-key')
        with patch('socket.getaddrinfo', side_effect=AssertionError('DNS forbidden')):
            result = self.router.dispatch('POST', '/v1/chat/completions',
                {'Authorization': 'Bearer '+self.router.demo_token},
                {'model': 'chat-default', 'messages': [{'role': 'user', 'content': 'synthetic'}], 'max_tokens': 8})
        self.assertEqual(result.status, 403)
        self.assertEqual(self.router.ledger.rows(), [])

    def test_production_bootstrap_does_not_auto_grant_admin(self):
        self.router.demo = False
        _, _, raw = self.call('GET', '/router/v1/ui-bootstrap')
        self.assertEqual(json.loads(raw), {'demo': False})


class ConsoleFrontendTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required for synthetic DOM/event tests')
    def test_real_app_module_events_with_synthetic_dom_and_fake_provider_configuration(self):
        class Parser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.root = {'tag': 'document', 'attrs': [], 'children': []}
                self.stack = [self.root]
            def handle_starttag(self, tag, attrs):
                item = {'tag': tag, 'attrs': [(k, v or '') for k, v in attrs], 'children': []}
                self.stack[-1]['children'].append(item)
                if tag not in {'meta', 'link', 'input', 'br', 'hr', 'img'}:
                    self.stack.append(item)
            def handle_startendtag(self, tag, attrs):
                self.stack[-1]['children'].append({'tag': tag, 'attrs': attrs, 'children': []})
            def handle_endtag(self, tag):
                if self.stack[-1]['tag'] == tag:
                    self.stack.pop()
            def handle_data(self, data):
                self.stack[-1]['children'].append(data)
        parser = Parser(); parser.feed((ROOT / 'services/model_router/ui/index.html').read_text(encoding='utf-8'))
        router = make_demo_router()
        try:
            payload = json.dumps({'html': parser.root, 'config': router._config}, ensure_ascii=False)
        finally:
            router.close()
        result = run_utf8(['node', 'tests/model_console_dom.mjs'], cwd=ROOT, input=payload,
            capture_output=True, text=True, encoding='utf-8', timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('No browser rendering performed', result.stdout)

    @unittest.skipUnless(shutil.which('node'), 'Node required for browser model contract')
    def test_form_round_trip_validation_prototype_keys_and_authenticated_crud_payloads(self):
        script = r'''
import assert from 'node:assert/strict';
import {toDraft,buildProfile,defaultEndpoint,eligible,filteredProfiles,RouterAPI,APIError} from './services/model_router/ui/model.mjs';
const scope={tenantId:'synthetic',workspaceId:'ui',namespace:'models'};
const draft=toDraft(null,'chat');Object.assign(draft,{id:'synthetic',displayName:'合成配置',baseUrl:'https://api.example.invalid/v1',secretRef:'env://SYNTHETIC_KEY'});
draft.endpointPath=defaultEndpoint(draft.protocol,draft.baseUrl);draft.models[0].upstreamModel='synthetic-model';
const first=buildProfile(draft,scope);assert.equal(first.endpointPaths.generate,'/chat/completions');
assert.equal(first.secretRef,'env://SYNTHETIC_KEY');assert.deepEqual(first.allowedScopes,[scope]);
const original=JSON.stringify(first),edit=toDraft(first);edit.models[0].upstreamModel='changed-model';
const changed=buildProfile(edit,scope,first);assert.equal(changed.revision,2);assert.equal(changed.modelMap.chat.upstreamModel,'changed-model');assert.equal(JSON.stringify(first),original);
assert(eligible(changed,{alias:'chat'}));assert.equal(filteredProfiles([changed],{alias:'chat'},'changed-model').length,1);
for(const patch of [{baseUrl:'javascript:alert(1)'},{baseUrl:'https://u:p@api.example.invalid'},{secretRef:'sk-not-an-env-reference'},{id:'bad id'}]) {
 assert.throws(()=>buildProfile({...draft,...patch},scope));
}
const bad=structuredClone(draft);bad.models[0].outputLimit=1000000;assert.throws(()=>buildProfile(bad,scope));
const duplicate=structuredClone(draft);duplicate.models.push({...duplicate.models[0]});assert.throws(()=>buildProfile(duplicate,scope));
const special=structuredClone(draft);special.models[0].alias='__proto__';const safe=buildProfile(special,scope);assert(Object.hasOwn(safe.modelMap,'__proto__'));assert.equal(Object.prototype.upstreamModel,undefined);
const extended=toDraft(first);extended.models.push({...extended.models[0],alias:'constructor'});assert(Object.hasOwn(buildProfile(extended,scope,first).modelMap,'constructor'));
const local=structuredClone(draft);local.baseUrl='http://127.0.0.1:8000';assert.throws(()=>buildProfile(local,scope));local.allowHttp=true;local.allowPrivate=true;assert.equal(buildProfile(local,scope).allowedPorts[0],8000);
const priced=structuredClone(draft);Object.assign(priced.models[0],{priced:true,currency:'USD',inputPerMillion:'1',outputPerMillion:'2'});assert.equal(buildProfile(priced,scope).modelMap.chat.pricing.revision,1);
const calls=[];const api=new RouterAPI('synthetic-admin',async(path,options)=>{calls.push({path,options});return {ok:true,status:200,json:async()=>({data:[]})};});
await api.call('PUT','profiles/synthetic',{scope,body:changed,revision:1});assert.equal(calls[0].options.headers['If-Match'],'1');assert.equal(calls[0].options.headers.Authorization,'Bearer synthetic-admin');assert.equal(calls[0].options.redirect,'error');assert(!calls[0].options.body.includes('synthetic-admin'));
const unicodeScope={...scope,workspaceId:'中文工作区'};await api.call('GET','profiles',{scope:unicodeScope});assert.deepEqual(JSON.parse(calls.at(-1).options.headers['X-Router-Scope']),unicodeScope);assert([...calls.at(-1).options.headers['X-Router-Scope']].every(c=>c.charCodeAt(0)<128));
api.fetcher=async()=>({ok:false,status:409,json:async()=>({error:{code:'route_revision_conflict'}})});await assert.rejects(api.call('POST','routes/chat/activate'),error=>error instanceof APIError&&error.status===409);
'''
        result = run_utf8(['node', '--input-type=module', '-e', script], cwd=ROOT, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_wheel_contains_entire_offline_ui_without_external_script_or_style(self):
        with tempfile.TemporaryDirectory() as directory:
            with zipfile.ZipFile(Path(directory) / build_wheel(directory)) as archive:
                for name in ('index.html', 'style.css', 'app.mjs', 'model.mjs'):
                    self.assertIn('services/model_router/ui/'+name, archive.namelist())
                html = archive.read('services/model_router/ui/index.html').decode()
                self.assertNotIn('<script src="http', html)
                self.assertNotIn('onclick=', html)
                self.assertIn('role="alert"', html)
        app = (ROOT / 'services/model_router/ui/app.mjs').read_text(encoding='utf-8')
        self.assertNotIn('localStorage', app)
        self.assertNotIn('innerHTML', app)
