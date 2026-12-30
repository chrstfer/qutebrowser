# SPDX-FileCopyrightText: Freya Bruhin (The Compiler) <mail@qutebrowser.org>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Test webenginetab."""

import http.server
import logging
import socketserver
import textwrap
import threading

import pytest
from qutebrowser.qt import sip
from qutebrowser.qt.core import QUrl
QtWebEngineCore = pytest.importorskip("qutebrowser.qt.webenginecore")
QWebEnginePage = QtWebEngineCore.QWebEnginePage
QWebEngineProfile = QtWebEngineCore.QWebEngineProfile
QWebEngineScriptCollection = QtWebEngineCore.QWebEngineScriptCollection
QWebEngineScript = QtWebEngineCore.QWebEngineScript

from qutebrowser.browser import greasemonkey
from qutebrowser.utils import usertypes
webenginetab = pytest.importorskip(
    "qutebrowser.browser.webengine.webenginetab")
webenginesettings = pytest.importorskip(
    "qutebrowser.browser.webengine.webenginesettings")

pytestmark = pytest.mark.usefixtures('greasemonkey_manager')


class ScriptsHelper:

    """Helper to get the processed (usually Greasemonkey) scripts."""

    def __init__(self, tab):
        self._tab = tab

    def get_scripts(self, prefix='GM-'):
        return [
            s for s in self._tab._widget.page().scripts().toList()
            if s.name().startswith(prefix)
        ]

    def get_profile_scripts(self, prefix='_qute_'):
        profile = self._tab._widget.page().profile()
        assert profile is not None
        return [
            s for s in profile.scripts().toList()
            if s.name().startswith(prefix)
        ]

    def get_script(self):
        scripts = self.get_scripts()
        assert len(scripts) == 1
        return scripts[0]

    def inject(self, scripts):
        self._tab._scripts._inject_greasemonkey_scripts(scripts)
        return self.get_scripts()


class TestWebengineScripts:

    """Test the _WebEngineScripts utility class."""

    @pytest.fixture
    def scripts_helper(self, webengine_tab):
        return ScriptsHelper(webengine_tab)

    def test_greasemonkey_undefined_world(self, scripts_helper, caplog):
        """Make sure scripts with non-existent worlds are rejected."""
        scripts = [
            greasemonkey.GreasemonkeyScript(
                [('qute-js-world', 'Mars'), ('name', 'test')], None)
        ]

        with caplog.at_level(logging.ERROR, 'greasemonkey'):
            injected = scripts_helper.inject(scripts)

        assert len(caplog.records) == 1
        msg = caplog.messages[0]
        assert "has invalid value for '@qute-js-world': Mars" in msg

        assert not injected

    @pytest.mark.parametrize("worldid", [-1, 257])
    def test_greasemonkey_out_of_range_world(self, worldid, scripts_helper, caplog):
        """Make sure scripts with out-of-range worlds are rejected."""
        scripts = [
            greasemonkey.GreasemonkeyScript(
                [('qute-js-world', worldid), ('name', 'test')], None)
        ]

        with caplog.at_level(logging.ERROR, 'greasemonkey'):
            injected = scripts_helper.inject(scripts)

        assert len(caplog.records) == 1
        msg = caplog.messages[0]
        assert "has invalid value for '@qute-js-world': " in msg
        assert "should be between 0 and" in msg

        assert not injected

    @pytest.mark.parametrize("worldid", [0, 10])
    def test_greasemonkey_good_worlds_are_passed(self, worldid,
                                                 scripts_helper, caplog):
        """Make sure scripts with valid worlds have it set."""
        scripts = [
            greasemonkey.GreasemonkeyScript(
                [('name', 'foo'), ('qute-js-world', worldid)], None
            )
        ]

        with caplog.at_level(logging.ERROR, 'greasemonkey'):
            scripts_helper.inject(scripts)

        assert scripts_helper.get_script().worldId() == worldid

    def test_greasemonkey_document_end_workaround(self, monkeypatch, scripts_helper):
        """Make sure document-end is forced when needed."""
        monkeypatch.setattr(greasemonkey.objects, 'backend',
                            usertypes.Backend.QtWebEngine)

        scripts = [
            greasemonkey.GreasemonkeyScript([
                ('name', 'Iridium'),
                ('namespace', 'https://github.com/ParticleCore'),
                ('run-at', 'document-start'),
            ], None)
        ]
        scripts_helper.inject(scripts)

        script = scripts_helper.get_script()
        assert script.injectionPoint() == QWebEngineScript.InjectionPoint.DocumentReady

    @pytest.mark.parametrize('run_at, expected', [
        # UserScript::DocumentElementCreation
        ('document-start', QWebEngineScript.InjectionPoint.DocumentCreation),
        # UserScript::DocumentLoadFinished
        ('document-end', QWebEngineScript.InjectionPoint.DocumentReady),
        # UserScript::AfterLoad
        ('document-idle', QWebEngineScript.InjectionPoint.Deferred),
        # default according to https://wiki.greasespot.net/Metadata_Block#.40run-at
        (None, QWebEngineScript.InjectionPoint.DocumentReady),
    ])
    def test_greasemonkey_run_at_values(self, scripts_helper, run_at, expected):
        if run_at is None:
            script = """
                // ==UserScript==
                // @name qutebrowser test userscript
                // ==/UserScript==
            """
        else:
            script = f"""
                // ==UserScript==
                // @name qutebrowser test userscript
                // @run-at {run_at}
                // ==/UserScript==
            """

        script = textwrap.dedent(script.lstrip('\n'))
        scripts = [greasemonkey.GreasemonkeyScript.parse(script)]
        scripts_helper.inject(scripts)

        assert scripts_helper.get_script().injectionPoint() == expected

    @pytest.mark.parametrize('header1, header2, expected_names', [
        (
            ["// @namespace ns1", "// @name same"],
            ["// @namespace ns2", "// @name same"],
            ['GM-ns1/same', 'GM-ns2/same'],
        ),
        (
            ["// @name same"],
            ["// @name same"],
            ['GM-same', 'GM-same-2'],
        ),
        (
            ["// @name same"],
            ["// @name sam"],
            ['GM-same', 'GM-sam'],
        ),
    ])
    def test_greasemonkey_duplicate_name(self, scripts_helper,
                                         header1, header2, expected_names):
        template = """
            // ==UserScript==
            {header}
            // ==/UserScript==
        """
        template = textwrap.dedent(template.lstrip('\n'))

        source1 = template.format(header="\n".join(header1))
        script1 = greasemonkey.GreasemonkeyScript.parse(source1)
        source2 = template.format(header="\n".join(header2))
        script2 = greasemonkey.GreasemonkeyScript.parse(source2)
        scripts_helper.inject([script1, script2])

        names = [script.name() for script in scripts_helper.get_scripts()]
        assert names == expected_names

        source3 = textwrap.dedent(template.lstrip('\n')).format(header="// @name other")
        script3 = greasemonkey.GreasemonkeyScript.parse(source3)
        scripts_helper.inject([script3])

    def test_qute_scripts_registered_on_profile(self, webengine_tab, scripts_helper):
        """Ensure _qute_* scripts live on profile and GM-* stays per-tab."""
        assert scripts_helper.get_scripts(prefix='_qute_') == []
        profile_names = {s.name() for s in scripts_helper.get_profile_scripts()}
        assert {'_qute_js', '_qute_stylesheet'} <= profile_names

        gm_script = greasemonkey.GreasemonkeyScript(
            [('name', 'local_gm')], 'window._gm = 1;')
        scripts_helper.inject([gm_script])
        assert [s.name() for s in scripts_helper.get_scripts(prefix='GM-')] == ['GM-local_gm']
        assert scripts_helper.get_profile_scripts(prefix='GM-') == []

    def test_inject_js_idempotent_deduplication(
        self, webengine_tab, scripts_helper, monkeypatch,
    ):
        """Skip redundant insert/remove calls when script attributes match."""
        scripts_obj = webengine_tab._scripts
        scripts_obj._inject_js('dedup_probe', 'window._probe = 1;', subframes=True)

        orig_insert = QWebEngineScriptCollection.insert
        orig_remove = QWebEngineScriptCollection.remove
        insert_calls = []
        remove_calls = []

        def tracked_insert(col, script):
            insert_calls.append(script.name())
            return orig_insert(col, script)

        def tracked_remove(col, script):
            remove_calls.append(script.name())
            return orig_remove(col, script)

        monkeypatch.setattr(QWebEngineScriptCollection, 'insert', tracked_insert)
        monkeypatch.setattr(QWebEngineScriptCollection, 'remove', tracked_remove)

        try:
            scripts_obj._inject_js('dedup_probe', 'window._probe = 1;', subframes=True)
            assert insert_calls == []
            assert remove_calls == []
            matching = [
                s for s in scripts_helper.get_profile_scripts()
                if s.name() == '_qute_dedup_probe'
            ]
            assert len(matching) == 1

            scripts_obj._init_stylesheet()
            assert insert_calls == []
            assert remove_calls == []
        finally:
            monkeypatch.undo()
            scripts_obj._remove_js('dedup_probe')

        remaining = [
            s for s in scripts_helper.get_profile_scripts()
            if s.name() == '_qute_dedup_probe'
        ]
        assert remaining == []

    @pytest.mark.parametrize('kwargs, attr_name, expected', [
        pytest.param(
            {'js_code': 'window._probe = 2;'},
            'sourceCode',
            'window._probe = 2;',
            id='source-code',
        ),
        pytest.param(
            {
                'js_code': 'window._probe = 1;',
                'world': QWebEngineScript.ScriptWorldId.MainWorld,
            },
            'worldId',
            QWebEngineScript.ScriptWorldId.MainWorld,
            id='world-id',
        ),
        pytest.param(
            {
                'js_code': 'window._probe = 1;',
                'injection_point': QWebEngineScript.InjectionPoint.DocumentReady,
            },
            'injectionPoint',
            QWebEngineScript.InjectionPoint.DocumentReady,
            id='injection-point',
        ),
        pytest.param(
            {
                'js_code': 'window._probe = 1;',
                'subframes': True,
            },
            'runsOnSubFrames',
            True,
            id='subframes',
        ),
    ])
    def test_inject_js_replaces_changed_script(
        self, webengine_tab, scripts_helper, kwargs, attr_name, expected,
    ):
        """Replace profile script when any guarded attribute changes."""
        scripts_obj = webengine_tab._scripts
        scripts_obj._inject_js('field_probe', 'window._probe = 1;')
        try:
            scripts_obj._inject_js('field_probe', **kwargs)
            matching = [
                s for s in scripts_helper.get_profile_scripts()
                if s.name() == '_qute_field_probe'
            ]
            assert len(matching) == 1
            assert getattr(matching[0], attr_name)() == expected
        finally:
            scripts_obj._remove_js('field_probe')

    def test_stylesheet_update_and_quirk_pruning(
        self, webengine_tab, scripts_helper, config_stub, tmp_path,
    ):
        """Update _qute_stylesheet and prune skipped or disabled quirks."""
        scripts_obj = webengine_tab._scripts
        css_path = tmp_path / 'user.css'
        css_path.write_text('body { color: rgb(1, 2, 3); }', encoding='utf-8')
        try:
            config_stub.val.content.user_stylesheets = [str(css_path)]
            stylesheets = [
                s for s in scripts_helper.get_profile_scripts()
                if s.name() == '_qute_stylesheet'
            ]
            assert len(stylesheets) == 1
            assert 'rgb(1, 2, 3)' in stylesheets[0].sourceCode()

            config_stub.val.content.site_specific_quirks.enabled = True
            config_stub.val.content.site_specific_quirks.skip = []
            scripts_obj._inject_site_specific_quirks()
            quirk_names = {
                s.name() for s in scripts_helper.get_profile_scripts('_qute_quirk_')
            }
            assert '_qute_quirk_discord' in quirk_names
            assert '_qute_quirk_whatsapp_web' in quirk_names

            config_stub.val.content.site_specific_quirks.skip = ['js-discord']
            scripts_obj._inject_site_specific_quirks()
            quirk_names = {
                s.name() for s in scripts_helper.get_profile_scripts('_qute_quirk_')
            }
            assert '_qute_quirk_discord' not in quirk_names
            assert '_qute_quirk_whatsapp_web' in quirk_names

            config_stub.val.content.site_specific_quirks.enabled = False
            scripts_obj._inject_site_specific_quirks()
            assert scripts_helper.get_profile_scripts('_qute_quirk_') == []
        finally:
            config_stub.val.content.user_stylesheets = []
            config_stub.val.content.site_specific_quirks.enabled = True
            config_stub.val.content.site_specific_quirks.skip = []
            scripts_obj._init_stylesheet()
            scripts_obj._inject_site_specific_quirks()

    def test_otr_profile_and_greasemonkey_isolation(
        self, web_tab_setup, redirect_webengine_data,
        tabbed_browser_stubs, mode_manager, monkeypatch,
    ):
        """Keep _qute_* scripts isolated per profile and GM-* per tab."""
        default_prof = QWebEngineProfile()
        private_prof = QWebEngineProfile()
        monkeypatch.setattr(webenginesettings, 'default_profile', default_prof)
        monkeypatch.setattr(webenginesettings, 'private_profile', private_prof)
        tabwidget = tabbed_browser_stubs[0].widget
        tabwidget.current_index = 0
        tabwidget.index_of = 0

        tab_default = None
        tab_private = None
        try:
            tab_default = webenginetab.WebEngineTab(
                win_id=0, mode_manager=mode_manager, private=False)
            tab_private = webenginetab.WebEngineTab(
                win_id=0, mode_manager=mode_manager, private=True)

            def_names = {s.name() for s in default_prof.scripts().toList()}
            priv_names = {s.name() for s in private_prof.scripts().toList()}
            assert {'_qute_js', '_qute_stylesheet'} <= def_names
            assert {'_qute_js', '_qute_stylesheet'} <= priv_names

            tab_default._scripts._inject_js('default_only', 'window._d = 1;')
            def_names = {s.name() for s in default_prof.scripts().toList()}
            priv_names = {s.name() for s in private_prof.scripts().toList()}
            assert '_qute_default_only' in def_names
            assert '_qute_default_only' not in priv_names

            gm_script = greasemonkey.GreasemonkeyScript(
                [('name', 'tab_only')], 'window._t = 1;')
            tab_default._scripts._inject_greasemonkey_scripts([gm_script])

            def_page_names = {
                s.name() for s in tab_default._widget.page().scripts().toList()
            }
            priv_page_names = {
                s.name() for s in tab_private._widget.page().scripts().toList()
            }
            def_prof_names = {s.name() for s in default_prof.scripts().toList()}
            priv_prof_names = {s.name() for s in private_prof.scripts().toList()}
            assert 'GM-tab_only' in def_page_names
            assert 'GM-tab_only' not in priv_page_names
            assert 'GM-tab_only' not in def_prof_names
            assert 'GM-tab_only' not in priv_prof_names
        finally:
            for tab in (tab_private, tab_default):
                if tab is not None:
                    tab.stop()
                    tab.private_api.shutdown()
                    sip.delete(tab._widget)
            sip.delete(private_prof)
            sip.delete(default_prof)

    def test_fresh_tab_redirect_preserves_qute_js(
        self, web_tab_setup, qtbot, redirect_webengine_data,
        tabbed_browser_stubs, mode_manager, monkeypatch,
    ):
        """Keep _qute_js active after cross-origin 301 redirect on fresh tab."""
        class TargetHandler(http.server.BaseHTTPRequestHandler):

            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.end_headers()
                self.wfile.write(
                    b'<html><body><a id="target" href="#">link</a></body></html>')

            def log_message(self, *args):
                pass

        t_srv = socketserver.TCPServer(('127.0.0.1', 0), TargetHandler)
        t_port = t_srv.server_address[1]
        threading.Thread(target=t_srv.serve_forever, daemon=True).start()

        class RedirectHandler(http.server.BaseHTTPRequestHandler):

            def do_GET(self):
                self.send_response(301)
                self.send_header('Location', f'http://localhost:{t_port}/')
                self.end_headers()

            def log_message(self, *args):
                pass

        r_srv = socketserver.TCPServer(('127.0.0.1', 0), RedirectHandler)
        r_port = r_srv.server_address[1]
        threading.Thread(target=r_srv.serve_forever, daemon=True).start()

        fresh_prof = QWebEngineProfile()
        monkeypatch.setattr(webenginesettings, 'default_profile', fresh_prof)
        tabwidget = tabbed_browser_stubs[0].widget
        tabwidget.current_index = 0
        tabwidget.index_of = 0

        tab = None
        try:
            tab = webenginetab.WebEngineTab(
                win_id=0, mode_manager=mode_manager, private=False)

            with qtbot.wait_signal(tab.load_finished, timeout=10000) as blocker:
                tab.load_url(QUrl(f'http://127.0.0.1:{r_port}/'))
            assert blocker.args == [True]
            assert tab.url().host() == 'localhost'

            with qtbot.wait_callback() as js_cb:
                tab.run_js_async(
                    'typeof window._qutebrowser',
                    js_cb,
                    world=usertypes.JsWorld.application,
                )
            js_cb.assert_called_with('object')

            with qtbot.wait_callback() as elem_cb:
                tab.elements.find_css(
                    'a',
                    elem_cb,
                    error_cb=lambda err: pytest.fail(str(err)),
                )
            assert len(elem_cb.args[0]) == 1
        finally:
            r_srv.shutdown()
            t_srv.shutdown()
            r_srv.server_close()
            t_srv.server_close()
            if tab is not None:
                tab.stop()
                tab.private_api.shutdown()
                sip.delete(tab._widget)
            sip.delete(fresh_prof)


class TestFindFlags:

    @pytest.mark.parametrize("case_sensitive, backward, expected", [
        (True, True, (QWebEnginePage.FindFlag.FindCaseSensitively |
                      QWebEnginePage.FindFlag.FindBackward)),
        (True, False, QWebEnginePage.FindFlag.FindCaseSensitively),
        (False, True, QWebEnginePage.FindFlag.FindBackward),
        (False, False, QWebEnginePage.FindFlag(0)),
    ])
    def test_to_qt(self, case_sensitive, backward, expected):
        flags = webenginetab._FindFlags(
            case_sensitive=case_sensitive,
            backward=backward,
        )
        assert flags.to_qt() == expected

    @pytest.mark.parametrize("case_sensitive, backward, expected", [
        (True, True, True),
        (True, False, True),
        (False, True, True),
        (False, False, False),
    ])
    def test_bool(self, case_sensitive, backward, expected):
        flags = webenginetab._FindFlags(
            case_sensitive=case_sensitive,
            backward=backward,
        )
        assert bool(flags) == expected

    @pytest.mark.parametrize("case_sensitive, backward, expected", [
        (True, True, "FindCaseSensitively|FindBackward"),
        (True, False, "FindCaseSensitively"),
        (False, True, "FindBackward"),
        (False, False, "<no find flags>"),
    ])
    def test_str(self, case_sensitive, backward, expected):
        flags = webenginetab._FindFlags(
            case_sensitive=case_sensitive,
            backward=backward,
        )
        assert str(flags) == expected


class TestWebEnginePermissions:

    def test_clipboard_value(self):
        # Ensure the ClipboardReadWrite permission is in the permission map,
        # despite us specifying it by number.
        permissions_cls = webenginetab._WebEnginePermissions
        try:
            clipboard = QWebEnginePage.Feature.ClipboardReadWrite
        except AttributeError:
            pytest.skip("enum member not available")
        assert clipboard in permissions_cls._options
        assert clipboard in permissions_cls._messages
