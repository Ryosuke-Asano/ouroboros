"""Opt-in Floorp Chrome checks using a disposable profile and the staged runtime.
Run as a subprocess only. Never point this at a personal browser profile.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any


def wait(fn: Any) -> Any:
    end = time.monotonic() + 18
    while time.monotonic() < end:
        if p.poll() is not None:
            raise RuntimeError("Floorp exited")
        v = fn()
        if v:
            return v
        time.sleep(0.25)
    raise TimeoutError("Floorp condition timeout")


def js(script: str) -> Any:
    return m.command("WebDriver:ExecuteScript", {"script": script, "args": []})["value"]


VITE = """import {build} from 'vite'
import path from 'node:path'
const r=p=>path.resolve(p)
const b=await build({configFile:false,logLevel:'error',resolve:{alias:{'#features-chrome':r('browser-features/chrome'),'#libs':r('libs'),'#i18n':r('i18n'),'@std/toml':r('node_modules/@jsr/std__toml/mod.js'),'@nora/solid-xul':r('libs/solid-xul/index.ts')}},build:{write:false,lib:{entry:r(process.argv[1]),name:'Suite',formats:['iife']},target:'esnext',minify:'esbuild',rollupOptions:{output:{inlineDynamicImports:true}}}})
process.stdout.write([b].flat()[0].output.find(f=>f.type==='chunk').code)"""


def require(ok: bool) -> None:
    if not ok:
        raise AssertionError("Floorp gesture preference mismatch")


def suites() -> None:
    for path in sys.argv[1:]:
        code = subprocess.check_output(["node", "--input-type=module", "-e", VITE, path], text=True)
        script = (
            "const finish=arguments[arguments.length-1];(async()=>{"
            + code
            + "\nawait Suite.runAllTests();return 'PASS'})().then(finish,e=>finish(String(e).slice(0,400)))"
        )
        r = m.command("WebDriver:ExecuteAsyncScript", {"script": script, "args": []})["value"]
        print(path, r, flush=True)
        if r != "PASS":
            raise AssertionError(path)


def check(boot: int) -> None:
    wait(lambda: js("return !!document.querySelector('#floorp-chrome-extras')"))
    time.sleep(2)
    if boot == 0:
        suites()
    if not gestures:
        return

    def read() -> Any:
        return js(
            "return [Services.prefs.getBoolPref('floorp.mousegesture.enabled',false),Services.prefs.getBoolPref('ui.context_menus.after_mouseup',false)]"
        )

    if boot == 0:
        js("Services.prefs.setBoolPref('floorp.mousegesture.enabled',false);")
        time.sleep(0.5)
        js(
            "Services.prefs.setBoolPref('ui.context_menus.after_mouseup',true); Services.prefs.savePrefFile(null);"
        )
        print("before restart", read())
        require(read() == [False, True])
    else:
        observed = read()
        print("after restart", observed)
        require(observed == [False, True])
        js(
            "const key='floorp.mousegesture.config'; const c=JSON.parse(Services.prefs.getStringPref(key)); c.showTrail=!c.showTrail; Services.prefs.setStringPref(key,JSON.stringify(c));"
        )
        time.sleep(0.6)
        require(read() == [False, True])
        print("PASS disabled config rerun")
        js("window.OpenBrowserWindow()")
        wait(
            lambda: js(
                "return Array.from(Services.wm.getEnumerator('navigator:browser')).filter(w=>w.document.querySelector('#floorp-chrome-extras')).length>=2"
            )
        )
        time.sleep(1)
        require(read() == [False, True])
        print("PASS disabled new window")
        js("Services.prefs.setBoolPref('ui.context_menus.after_mouseup',false);")
        js("Services.prefs.setBoolPref('floorp.mousegesture.enabled',true);")
        try:
            wait(lambda: read() == [True, True])
            js("Services.prefs.setBoolPref('floorp.mousegesture.enabled',false);")
            wait(lambda: read() == [False, False])
        except TimeoutError:
            raise AssertionError("Gesture transition did not update the preference") from None
        print("PASS enabled and explicit disable")


if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd() / "tools/workspace-restart-development"))
    from protocol import Marionette  # type: ignore[import-not-found]  # noqa: E402

    gestures = any("/mouse-gesture/" in path for path in sys.argv[1:])
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    with tempfile.TemporaryDirectory(prefix="ooo-floorp-") as d:
        profile = Path(d)
        prefs = {
            "dom.ipc.processPrelaunch.enabled": False,
            "dom.ipc.processCount": 2,
            "dom.ipc.processCount.webIsolated": 1,
            "marionette.port": 0,
            "floorp.mcp.enabled": False,
            "browser.shell.checkDefaultBrowser": False,
            "browser.startup.page": 0,
            "browser.aboutwelcome.enabled": False,
            "browser.startup.homepage_override.mstone": "ignore",
            "datareporting.policy.dataSubmissionEnabled": False,
            "browser.tabs.warnOnClose": False,
            "browser.sessionstore.resume_from_crash": False,
            "network.captive-portal-service.enabled": False,
            "network.connectivity-service.enabled": False,
        }
        (profile / "user.js").write_text(
            "".join(f'user_pref("{k}",{json.dumps(v)});\n' for k, v in prefs.items())
        )
        os.sched_setaffinity(0, sorted(os.sched_getaffinity(0))[:2])
        for boot in range(2 if gestures else 1):
            log = profile / "startup.log"
            with log.open("w") as f:
                p = subprocess.Popen(
                    [
                        "_dist/bin/floorp/floorp",
                        "--headless",
                        "--no-remote",
                        "--profile",
                        d,
                        "--marionette",
                        "--new-window",
                        "about:blank",
                    ],
                    env=dict(os.environ, MOZ_REMOTE_ALLOW_SYSTEM_ACCESS="1"),
                    stdout=f,
                    stderr=f,
                    start_new_session=False,
                )
            try:
                port = int(
                    wait(
                        lambda: re.search(
                            r"Marionette\s+INFO\s+Listening on port (\d+)",
                            log.read_text(errors="ignore"),
                        )
                    )[1]
                )
                m = Marionette(port, lambda: None, lambda _: None)
                check(boot)
                m.command("Marionette:SetContext", {"value": "chrome"})
                m.schedule_quit()
                if p.wait(timeout=12) != 0:
                    raise RuntimeError("Floorp shutdown failed")
            except AssertionError:
                print("FAIL focused assertion", flush=True)
                raise SystemExit(1) from None
            finally:
                try:
                    p.terminate()
                    p.wait(timeout=4)
                except ProcessLookupError:
                    pass
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
