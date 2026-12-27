"""`cq portal serve` — the project portal: the shell of panels over the store of the current project.

The request logic is `Portal.handle`, a pure function of (method, target, headers, body) that the
tests call without a socket; `make_server` only wraps it in a `ThreadingHTTPServer`. The store is
read in-process through the module `cq` lends as `portal.store` (`quenching.specs.store_loan`), so
this pillar never imports `specs`.

A panel write is followed by a push of the store's pending writes, in the background (`send_soon` of
the loan); `/api/shell` says `unsent` while the remote lacks any, `GET /api/send` answers it alone,
and `POST /api/send` tries again.

Nothing renews itself: a page reads the store as this clone holds it, and `POST /api/refresh`, which
the person clicks, fetches it (`refresh` of the loan). It is no write, so a read-only portal takes it,
and it holds no lock, so the pages go on answering meanwhile.

Routes: `GET /` (the shell page), `GET /static/<file>` (the shell's assets), `GET /screens/<id>.js`
(a panel's screen), `GET /brand/logo` and `GET /brand/brand.css` (what `shared.portal.brand` declares,
`quenching/common/brand.py`), `GET /api/frame` (the project, the sections and the panels, read without the
store), `GET /api/shell` (the same, every panel with its summary, and the inbox),
`GET /api/panels/<id>/<read>` and `POST /api/panels/<id>/<write>`. `GET /api/search` is what the panels list for the
search, asked when the palette opens: `{items, unread}`.

The frame, the shell and every panel read carry `denied` while the role policy refuses this person a write:
`{"<panel>/<write>": "<who may>"}`, asked of the same guard the write asks, so a screen offers no button the server
would answer 403 to. The refusal stays the server's.

A host may mount this core with panels of its own (`extension.py`), served outside the lock and under a deadline, and
may answer for the person of each request in place of the loopback gates (`host.py`). `cq portal serve` does neither.
`GET /screens/<id>.css` and `GET /extensions/<name>/<file>` serve what an extension declared, by its exact path.

SECURITY (`docs/standards/architecture/specs-portal.md` §Security guarantees, the same codes as
`cq specs serve`)
* One of two ways in, never neither: the token with the three loopback gates below, or `caller`, the function an
  embedding host gives, asked on every request, assets included. With no `Caller` the answer is a 401.
* Under a host the work screens only read, refused here and again under the store (`store_loan.acting`); a write of an
  extension needs its action in `Caller.actions`. What is kept between requests is kept per caller.
* Loopback only: a non-loopback `--host` is refused before a socket opens.
* A random per-run token is required on every `/api/` call and for the page, carried by the
  `qtoken` cookie (`HttpOnly; SameSite=Strict; Path=/`) or the `X-Quenching-Token` header; never
  in a URL. The printed URL holds a one-use nonce that `GET /?nonce=` trades for the cookie.
  Static assets and screens carry no project data and need nothing; the brand routes need the token.
* The logo route serves the one declared file, never a path of the request.
* `Host` must name the bound loopback address; `Origin`, when sent, must be this server, and every
  POST must send it.
* Writes need `application/json`, at most `MAX_BODY` bytes, and are refused server-side under
  `--read-only` or a read-only store; each write passes the role policy of its action.
* Every page and asset carries a CSP with no inline script or style and no other origin.
"""
from __future__ import annotations

import contextlib
import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
import weakref
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import Future, TimeoutError as Late
from contextvars import ContextVar, copy_context
from email import errors
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from quenching.common.git import unattended
from quenching.common import brand, language
from quenching.common.lent import borrow
from quenching.common.loopback import bind_refusal, is_loopback
from quenching.common.output import OK, emit, printable, refuse, stdout
from quenching.portal.extension import ENDS, FAILURES, Extension, Guest, HostRefused, mount, plain, tell
from quenching.portal.panel import (ACTIONS, Action, Caller, Panel, PortalContext, Refused, Request, check,
                                    weight)
from quenching.portal.panels import all_panels
from quenching.portal.words import language as spoken, speaking, tr

STORE = "portal.store"  # the capability name `cq` lends under
TOKEN_HEADER = "X-Quenching-Token"
#: The language the page was drawn in: until it is loaded again, it is answered in the words it shows.
LANGUAGE_HEADER = "x-quenching-language"
LANGUAGES = language.LANGUAGES
COOKIE_NAME = "qtoken"
MAX_BODY = 1_000_000
#: The written forms the server remembers.
MAX_KEYS = 256
#: Under a host: how many of them each person keeps, and all of them together.
MAX_KEYS_EACH, MAX_KEYS_ALL = 32, 1024
#: The bytes of their answers, for all and for each person under a host. Past them only the text of an answer goes, never
#: the record that the form was written.
MAX_KEYS_BYTES, MAX_KEYS_BYTES_EACH = 16_000_000, 2_000_000
MAX_MADE = 200                  # bytes of what a form created that stay with its record
MAX_DEPTH = 32                  # no write sends a body nested deeper
MAX_DRAIN = 4_000_000           # read off a refused body before the connection closes
#: How long the shell waits for what the extensions' panels say of themselves, all together (seconds).
GUEST_WAIT = 5.0
#: The threads one question to a panel of an extension may hold, for one person (whatever their credential) and for all
#: of them: a search that hangs takes none from the summary.
MAX_THREADS_EACH, MAX_THREADS_ALL = 8, 64
#: The core panels that change the installation: never served by a host that answers for other people.
INSTALLS = ("configuracao", "deploy")
MAX_TODAY = 7  # the newest events of the day the home screen lists
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
#: The person of the request being answered, where a host answers for people.
_CALLER: ContextVar[Caller | None] = ContextVar("quenching_portal_caller", default=None)
_NAME = re.compile(r"^[a-z0-9-]+$")
# Browsers ask for `/favicon.ico` on their own; a 404 there is the one error in every screen's console.
FAVICON = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16">'
           b'<rect width="16" height="16" rx="3" fill="#4b5563"/>'
           b'<path d="M4 5h8M4 8h8M4 11h5" stroke="#fff" stroke-width="1.5"/></svg>')
#: What the parser of the headers notes about a body, which it is never given.
_OF_THE_BODY = (errors.NoBoundaryInMultipartDefect, errors.StartBoundaryNotFoundDefect, errors.CloseBoundaryNotFoundDefect,
                errors.InvalidMultipartContentTransferEncodingDefect, errors.MultipartInvariantViolationDefect)
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer"}


def assets_dir() -> Path | None:
    """The shell's assets: `QUENCHING_PORTAL_DIR/shell`, else `portal/shell/` beside `bin/` (the
    plugin and the reader) or beside `scripts/` (the Codex translation)."""
    env = os.environ.get("QUENCHING_PORTAL_DIR")
    here = Path(__file__).resolve()
    for candidate in ([Path(env)] if env else []) + [here.parents[3] / "portal",
                                                    here.parents[4] / "portal"]:
        if (candidate / "shell" / "index.html").is_file():
            return candidate / "shell"
    return None


def _encoded(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8", "backslashreplace")


def _json(status: int, obj) -> tuple[int, dict, bytes]:
    return status, {"Content-Type": "application/json; charset=utf-8", "Content-Security-Policy": CSP,
                    **_HEADERS}, _encoded(obj)


def _error(status: int, code: str, message: str, extra: dict | None = None) -> tuple[int, dict, bytes]:
    return _json(status, {**(extra or {}), "ok": False, "code": code, "error": message, "message": message})


def _again(refused: Refused) -> Refused:
    """The same refusal as the page reads it, which is what may be kept: with no traceback, whose frames would keep the
    whole form. One that the code of a project built wrong is a failure."""
    try:
        if not isinstance(refused.status, int) or not 400 <= refused.status <= 599:
            raise ValueError("a refusal is a 4xx or a 5xx")
        return Refused(refused.status, plain(refused.code), plain(refused.message), plain(refused.extra))
    except Exception as exc:  # noqa: BLE001 — named in the answer and on stderr
        tell("a refusal", exc)
        return Refused(500, "sp-portal-failure", f"a refusal could not be answered: {type(exc).__name__}")


def _refusal(refused: Refused) -> tuple[int, dict, bytes]:
    said = _again(refused)
    return _error(said.status, said.code, said.message, said.extra)


def _is_json(headers: dict) -> bool:
    """Whether the body is declared as JSON. The media type alone counts: a page of another site may send a `text/plain`
    whose parameter reads `application/json` without asking first."""
    return headers.get("content-type", "").partition(";")[0].strip().lower() == "application/json"


def _payload(answer: object, guest: bool) -> dict:
    """The body a write answers with."""
    said = plain(answer) if guest else answer
    return {"ok": True, **(said if isinstance(said, dict) else {"result": said})}


class _Same:
    """An object as part of a key, equal only to itself and never kept alive by it."""

    def __init__(self, what: object) -> None:
        self._ref, self._id = weakref.ref(what), id(what)

    def __hash__(self) -> int:
        return hash(self._id)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Same) and (mine := self._ref()) is not None and mine is other._ref()


def _validated(headers: dict, obj) -> tuple[int, dict, bytes]:
    """A read with a change token: the ETag hashes the content, and a matching `If-None-Match`
    is a bodyless 304, so reading a screen again costs no transfer when nothing moved."""
    status, head, body = _json(200, obj)
    tag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    head = {**head, "ETag": tag}
    if headers.get("if-none-match") == tag:
        return 304, head, b""
    return status, head, body


def _unusable(data: object) -> str:
    """Why a parsed body cannot be taken: nested too deep for the code that reads it, or holding text no file
    can store. "" when it can."""
    pending = [(data, 1)]
    while pending:
        value, depth = pending.pop()
        if isinstance(value, (dict, list)):
            if depth > MAX_DEPTH:
                return "the body is nested too deeply"
            inner = [*value, *value.values()] if isinstance(value, dict) else value
            pending.extend((v, depth + 1) for v in inner)
        elif isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                return "the body holds text that is not valid UTF-8 (a lone surrogate)"
    return ""


class Portal:
    """One portal over one project root. Every call to a core panel happens under `self.lock`; an extension's panel
    never holds it, so one that is slow delays no other screen."""

    def __init__(self, root: str, token: str | None = None, *, caller: Callable[[Request], Caller | None] | None = None,
                 extensions: Iterable[Extension] = (), core: Iterable[str] | None = None, store=None, lender=None,
                 read_only: bool = False, host: str = "127.0.0.1", port: int = 0, nonce: str | None = None,
                 panels: list[Panel] | None = None, assets: Path | None = None, language: str | None = None) -> None:
        if bool(token) == (caller is not None) or not (caller is None or callable(caller)):
            raise HostRefused("sp-portal-no-gate", "a portal needs one way in: the token of a loopback server, or a "
                                                   "host's function that says who is calling")
        if caller is None and not is_loopback(host):
            raise HostRefused("sp-serve-host", f"a portal with a token binds loopback only; '{host}' is refused")
        if caller is not None and lender is not None and not hasattr(lender, "acting"):
            raise HostRefused("sp-portal-no-gate", "this store cannot answer for the person of a request")
        if language is not None and language not in LANGUAGES:
            raise HostRefused("sp-portal-language", f"the portal has no words in {language!r}",
                              f"choose from {', '.join(LANGUAGES)}")
        self.language = language
        self.root, self.token, self.read_only = root, token or "", read_only
        self.caller_of = caller
        self.store, self.lender = store, lender
        self.host, self.port = host, port
        self.nonce: str | None = nonce if nonce is not None else secrets.token_urlsafe(18)
        extensions = tuple(extensions)
        with speaking(self._language({})):       # what a panel says of itself is read once, here
            self.mounted = mount(extensions, {p.id for p in all_panels()} if extensions else set())
        self.panels = [*self._core(panels, core), *self.mounted.panels]
        self.assets = assets if assets is not None else assets_dir()
        self.lock = threading.RLock()
        #: (`_who`, route, key) of each written form, the oldest first -> (digest of the body, status, what it created)
        self._written: dict = {}
        self._answered: dict = {}       # the same key -> (digest, answer, bytes, language), while its text is kept
        self._asking: dict = {}         # (extension's panel, question, `_who`) -> its answer, while it is asked
        self._threads: Counter = Counter()      # panel, and (panel, person's id) -> the threads it holds
        self._salt = secrets.token_bytes(32)
        self._keeping = threading.Lock()    # held only to change the four above

    def _core(self, panels: list[Panel] | None, core: Iterable[str] | None) -> list[Panel]:
        """The core's panels: the ones the host chose, or every one it may have."""
        found = list(all_panels() if panels is None else panels)
        for panel in found:
            broken = check(panel)
            if broken:
                raise ValueError(broken)
        barred = INSTALLS if self.caller_of is not None else ()
        if core is None:
            return [p for p in found if p.id not in barred]
        wanted = {core} if isinstance(core, str) else set(core)
        if unknown := wanted - {p.id for p in found}:
            raise HostRefused("sp-portal-core", f"no core panel is called {', '.join(sorted(map(str, unknown)))}",
                              f"choose from {', '.join(p.id for p in found)}")
        if refused := wanted.intersection(barred):
            raise HostRefused("sp-portal-core", f"{', '.join(sorted(refused))} changes the installation, and a host "
                                                "that answers for other people does not serve it")
        return [p for p in found if p.id in wanted]

    # ── gates ────────────────────────────────────────────────────────────────────────────
    def allowed_hosts(self) -> set[str]:
        names = {self.host, "localhost", "127.0.0.1", "[::1]"} if self.host in (
            "127.0.0.1", "localhost", "::1") else {self.host}
        return {f"{n}:{self.port}".lower() for n in names}

    def check_host(self, headers: dict) -> bool:
        return headers.get("host", "").lower() in self.allowed_hosts()

    def check_origin(self, headers: dict, required: bool = False) -> bool:
        origin = headers.get("origin")
        if origin is None:
            return not required
        return origin.lower() in {f"http://{h}" for h in self.allowed_hosts()}

    def check_token(self, headers: dict) -> bool:
        given = headers.get(TOKEN_HEADER.lower())
        if given is None:
            jar = SimpleCookie()
            try:
                jar.load(headers.get("cookie", ""))
            except CookieError:
                return False
            morsel = jar.get(COOKIE_NAME)
            given = morsel.value if morsel else None
        return bool(given) and hmac.compare_digest(str(given), self.token)

    def admitted(self, headers: dict) -> bool:
        """Whether this request may see the project: the token, or the person the host answered for."""
        return self.check_token(headers) if self.caller_of is None else _CALLER.get() is not None

    def _who(self) -> tuple | None:
        """What must be the same for one request to be answered with what another one got, None on loopback: the id,
        the person, the actions and the credential of the caller. Of a credential in text only a keyed digest is
        kept; another object is only itself; one that cannot be told apart is never the same twice."""
        caller = _CALLER.get()
        if caller is None:
            return None
        held = caller.credential
        if isinstance(held, (str, bytes)):
            data = held if isinstance(held, bytes) else held.encode("utf-8", "surrogatepass")
            held = type(held).__name__, hmac.digest(self._salt, data, "sha256")
        elif held is not None:
            try:
                held = _Same(held)
            except TypeError:
                held = object()
        return caller.id, caller.person, caller.actions, held

    def redeem_nonce(self, given: str | None) -> bool:
        """The one-use nonce of the printed URL: true once, then never again."""
        with self.lock:
            if not given or self.nonce is None or not hmac.compare_digest(given, self.nonce):
                return False
            self.nonce = None
            return True

    def writes_blocked(self, guest: bool = False) -> str:
        """Why no write runs, "" when they do; `guest` asks for the panels of an extension."""
        if self.caller_of is not None:
            return "the host opened the portal to read only" if self.read_only else \
                "" if guest else "the work screens only read under a host that answers for other people"
        if self.read_only:
            return "the portal was started with --read-only"
        return self.lender.writes_blocked() if self.lender is not None else ""

    def _ungranted(self, write: Action) -> tuple[str, str] | None:
        """`(code, why)` when the host did not give this person what an extension's write takes. A write that names no
        action is given to nobody, and one of the role policy writes to the store, which only reads here."""
        if self.caller_of is None:
            return None
        caller, needed = _CALLER.get(), {write.action, *write.also}
        if needed.intersection(ACTIONS):
            return "sp-read-only", "writes to the store are disabled under a host that answers for other people"
        if caller is None or not write.action or not needed <= caller.actions:
            return "sp-portal-not-allowed", "the host of this portal does not allow you to do this"
        return None

    def cookie(self) -> str:
        return f"{COOKIE_NAME}={self.token}; HttpOnly; SameSite=Strict; Path=/"

    def context(self, guest: bool = False) -> PortalContext:
        return PortalContext(self.root, os.path.basename(os.path.normpath(self.root)) or self.root,
                             store=None if guest else self.store, read_only=bool(self.writes_blocked(guest)),
                             caller=_CALLER.get(), language=spoken())

    def panel(self, panel_id: str) -> Panel | None:
        return next((p for p in self.panels if p.id == panel_id), None)

    # ── request entry ────────────────────────────────────────────────────────────────────
    def handle(self, method: str, target: str, headers: dict[str, str],
               body: bytes = b"") -> tuple[int, dict, bytes]:
        # Every request, so no route can forget it: a push or fetch made while answering asks nobody.
        given, headers = headers, {k.lower(): v for k, v in headers.items()}
        if len(headers) != len(given):      # two spellings of one header: whoever reads it may read the other
            return _error(400, "sp-portal-repeated-header", "a header is repeated in another case")
        with unattended(), speaking(self._language(headers)):
            if self.caller_of is None:
                try:
                    return self._handle(method, target, headers, body)
                except ENDS as exc:
                    tell(method, exc)
                    return _error(500, "sp-portal-failure", f"the portal failed: {type(exc).__name__}")
            return self._handle_for(method, target, headers, body)

    def _language(self, headers: dict[str, str]) -> str:
        """The language to answer in: the one the page was drawn in, the host's, the project's."""
        drawn = headers.get(LANGUAGE_HEADER)
        return drawn if drawn in LANGUAGES else self.language or language.read(self.root).code

    def _handle_for(self, method: str, target: str, headers: dict[str, str],
                    body: bytes) -> tuple[int, dict, bytes]:
        """The request of the person the host names. Whatever fails is answered here without its message, which may be
        about somebody else, and never reaches the host's own server."""
        try:
            caller = self.caller_of(Request(method, target, dict(headers)))
            if not isinstance(caller, Caller):
                return _error(401, "sp-portal-no-caller", "the host of this portal did not say who is calling")
            held = _CALLER.set(caller)
            try:
                with (self.lender.acting(caller.id, caller.person) if self.lender is not None
                      else contextlib.nullcontext()):
                    return self._handle(method, target, headers, body)
            finally:
                _CALLER.reset(held)
        except Refused as refused:
            return _refusal(refused)
        except FAILURES as exc:  # noqa: BLE001 — named in the answer and on stderr
            tell(f"{method} {printable(target.partition('?')[0][:200])}", exc)      # a target that cannot be parsed too
            return _error(500, "sp-portal-failure", f"the portal failed: {type(exc).__name__}")

    def _handle(self, method: str, target: str, headers: dict[str, str],
                body: bytes) -> tuple[int, dict, bytes]:
        if self.caller_of is None:      # a host that answers for the person makes these checks itself
            if not self.check_host(headers):
                return _error(403, "sp-portal-bad-host", "Host header is not this server")
            if not self.check_origin(headers, required=method == "POST"):
                return _error(403, "sp-portal-bad-origin", "Origin is not this server")
        parts = urlsplit(target)
        path, query = parts.path, parse_qs(parts.query)
        if path.startswith("/api/"):
            return self._api(method, path, query, headers, body)
        if method not in ("GET", "HEAD"):
            return _error(405, "sp-portal-method", "static files are read-only")
        if path in ("/", "/index.html"):
            if self.admitted(headers):
                return self._index()
            if method == "GET" and self.redeem_nonce((query.get("nonce") or [None])[0]):
                # 200 + meta refresh, not a 303: WebKitGTK drops the Strict cookie on the request
                # that follows a redirect of a script-started navigation.
                page = ('<!doctype html><meta charset="utf-8">'
                        f'<meta http-equiv="refresh" content="0; url={html.escape("/")}">')
                return 200, {"Content-Type": "text/html; charset=utf-8", "Set-Cookie": self.cookie(),
                             "Content-Security-Policy": "default-src 'none'", **_HEADERS}, \
                    page.encode("utf-8")
            return _error(401, "sp-portal-token", "open the URL `cq portal serve` printed")
        if path == "/favicon.ico":
            return 200, {"Content-Type": "image/svg+xml", "Content-Security-Policy": CSP, **_HEADERS}, FAVICON
        if path.startswith("/static/"):
            return self._file(unquote(path[len("/static/"):]))
        if path in ("/brand/logo", "/brand/brand.css"):
            return self._brand(path, headers)
        declared = self.mounted.files.get(path)
        if declared is not None:
            return self._declared(declared, headers)
        match = re.fullmatch(r"/screens/([a-z0-9-]+)\.js", path)
        if match:
            found = self.panel(match.group(1))
            if found is not None and found.screen:
                return self._file(f"screens/{found.id}.js")
        return _error(404, "sp-portal-not-found", f"no such asset: {path}")

    def _declared(self, file: Path, headers: dict) -> tuple[int, dict, bytes]:
        """A file an extension declared. It is the project's code, so it needs what the project's data needs."""
        if not self.admitted(headers):
            return _error(401, "sp-portal-token", "a valid token is required for the files of an extension")
        try:
            # what the link leads to may have changed since the start
            if file.resolve().suffix != file.suffix or not file.is_file():
                raise FileNotFoundError(file)
            content = file.read_bytes()
        except (OSError, RuntimeError):
            return _error(404, "sp-portal-not-found", "a file the extension declared cannot be read")
        kind = "text/css" if file.suffix == ".css" else "text/javascript"
        return 200, {"Content-Type": f"{kind}; charset=utf-8", "Content-Security-Policy": CSP, **_HEADERS}, content

    def _brand(self, path: str, headers: dict) -> tuple[int, dict, bytes]:
        if not self.admitted(headers):
            return _error(401, "sp-portal-token", "a valid token is required for the brand")
        found = brand.read(self.root)
        if path == "/brand/brand.css":
            return 200, {"Content-Type": "text/css; charset=utf-8", "Content-Security-Policy": CSP,
                         **_HEADERS}, brand.css(found.accent).encode("utf-8")
        if not found.logo:
            return _error(404, "sp-portal-no-logo", "this project declares no logo the portal can show")
        return 200, {"Content-Type": found.logo_type, "Content-Security-Policy": f"{CSP}; sandbox",
                     **_HEADERS}, found.logo

    def _file(self, name: str) -> tuple[int, dict, bytes]:
        if self.assets is None:
            return _error(500, "sp-portal-assets", "the portal assets are not installed")
        root = self.assets.resolve()
        try:
            file = (root / name).resolve()
            part = file.relative_to(root).parts if root in file.parents and file.is_file() else ()
        except (OSError, RuntimeError, ValueError):     # a name no system can look up
            part = ()
        # the files of a screen are served while its panel is mounted
        if not part or part[0] == "screens" and not self._serves(part[1].removesuffix(".js")):
            return _error(404, "sp-portal-not-found", f"no such asset: /{name}")
        ctype = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if file.suffix == ".js":
            ctype = "text/javascript"
        return 200, {"Content-Type": f"{ctype}; charset=utf-8", "Content-Security-Policy": CSP,
                     **_HEADERS}, file.read_bytes()

    def _index(self) -> tuple[int, dict, bytes]:
        """The page in the portal's language, which the shell reads from `<html lang>`."""
        status, head, page = self._file("index.html")
        if status == 200 and (code := spoken()) != language.DEFAULT:
            page = page.replace(b'<html lang="pt-BR">', f'<html lang="{code}">'.encode())
            for sentence, words in (("Portal do projeto", tr("Portal do projeto")),
                                    ("Carregando o portal…", tr("Carregando o portal…"))):
                page = page.replace(sentence.encode(), html.escape(words).encode())
        return status, head, page

    def _serves(self, panel_id: str) -> bool:
        panel = self.panel(panel_id)
        return panel is not None and not isinstance(panel, Guest)

    def _api(self, method, path, query, headers, body):
        if method not in ("GET", "POST"):
            return _error(405, "sp-portal-method", "GET or POST only")
        if not self.admitted(headers):
            return _error(401, "sp-portal-token", "a valid token is required on every API call")
        if not os.path.isdir(self.root):
            return _error(410, "sp-portal-root-missing", f"the project{self._place(' at ')} is gone: put it back, or "
                                                         "stop this server")
        route = path[len("/api/"):].strip("/").split("/")
        if method == "GET" and route == ["frame"]:
            return _json(200, self.frame())
        if method == "GET" and route == ["shell"]:
            return _validated(headers, self.shell())
        if method == "GET" and route == ["search"]:
            return _validated(headers, self.search())
        if method == "GET" and route == ["send"]:
            return _json(200, {"unsent": self._unsent(self.context()).get("unsent")})
        if method == "POST" and route == ["refresh"]:
            if not _is_json(headers):
                return _error(415, "sp-portal-content-type", "send application/json")
            return _json(200, self.refresh())
        resend = method == "POST" and route == ["send"]
        if not resend and (len(route) != 3 or route[0] != "panels" or not all(_NAME.match(r) for r in route[1:])):
            return _error(404, "sp-portal-not-found", f"no such route: {path}")
        panel_id, name = ("", "") if resend else (route[1], route[2])
        if method == "GET":
            return self._read(panel_id, name, {k: v[-1] for k, v in query.items()}, headers)
        why = self.writes_blocked(isinstance(self.panel(panel_id), Guest))
        if why:
            return _error(403, "sp-read-only", f"writes are disabled: {why}")
        if not _is_json(headers):
            return _error(415, "sp-portal-content-type", "send application/json")
        if len(body) > MAX_BODY:
            return _error(413, "sp-portal-too-large", "request body too large")
        try:
            data = json.loads(body.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError):
            return _error(400, "sp-portal-bad-json", "the body is not valid JSON")
        except RecursionError:
            return _error(400, "sp-portal-bad-json", "the body is nested too deeply")
        if not isinstance(data, dict):
            return _error(400, "sp-portal-bad-json", "the body must be a JSON object")
        if why := _unusable(data):
            return _error(400, "sp-portal-bad-json", why)
        if route == ["send"]:       # try again: pushes what was written, adds no permission
            self._send(0)
            return _json(200, {"ok": True})
        return self._write(panel_id, name, data)

    def _send(self, delay: float | None = None) -> None:
        send = getattr(self.lender, "send_soon", None)
        if send is not None:
            send(self.root, delay)

    def refresh(self) -> dict:
        """Bring the store up to date, waiting for the network; `storeRead` when it did not answer. Then the extensions'
        panels drop what they keep, so what the page reads next is new too; one that hangs is left behind."""
        renew = getattr(self.lender, "refresh", None)
        if renew is not None:
            renew(self.root)
        until = time.monotonic() + GUEST_WAIT
        for asked in [self._ask(guest, "renew") for guest in self.mounted.panels if guest.panel is not None]:
            with contextlib.suppress(Late):
                asked.result(max(0.0, until - time.monotonic()))
        return {"ok": True, **self._store_read()}

    # ── the shell and the panels ─────────────────────────────────────────────────────────
    def _summary(self, panel: Panel, ctx: PortalContext) -> dict:
        try:
            why = panel.available(ctx)
            if why:
                return {"state": "unknown", "waiting": 0, "text": "", "source": tr(panel.source),
                        "reason": why}
            said = panel.summary(ctx).payload()
            return {**said, "source": tr(said["source"])}
        except Exception as exc:  # noqa: BLE001 — one panel's failure is its own state
            return {"state": "unknown", "waiting": 0, "text": "", "source": tr(panel.source),
                    "reason": tr("o resumo falhou: {kind}", kind=type(exc).__name__)}

    def _one_read(self):
        """The lender's one state of the store for the page being read, where it offers one."""
        hold = getattr(self.lender, "one_read", None)
        return hold(self.root) if hold is not None else contextlib.nullcontext()

    def _store_read(self) -> dict:
        """`{"storeRead": …}` while the store's last fetch stands refused, else {}."""
        notice = getattr(self.store, "read_notice", lambda: None)()
        return {"storeRead": notice} if notice else {}

    def _place(self, before: str = "") -> str:
        """Where the project is on disk, for the person at this machine only."""
        return before + self.root if self.caller_of is None else ""

    def _ask(self, guest: Guest, question: str = "answers") -> Future:
        """What `guest` says of itself to this person (or its `renew`), on a thread of its own. One question at a time
        for each: while a panel does not answer, who asks again waits for the same one. Callers that differ never
        share one, so a login whose credential is new on each request is held by the number of threads."""
        key, caller = (guest.id, question, self._who(), spoken()), _CALLER.get()
        held_by, whole = (guest.id, question, caller and caller.id), (guest.id, question)
        with self._keeping:
            if (asked := self._asking.get(key)) is not None:
                return asked
            asked = Future()
            if self._threads[held_by] >= MAX_THREADS_EACH or self._threads[whole] >= MAX_THREADS_ALL:
                asked.set_result(guest.lost(question, text=tr("ainda não respondeu a pedidos anteriores"), partial=True))
                return asked
            self._asking[key] = asked
            self._threads.update((held_by, whole))
        ctx, held = self.context(guest=True), copy_context()

        def ended() -> None:
            with self._keeping:
                del self._asking[key]
                self._threads.subtract((held_by, whole))
                for name in (held_by, whole):
                    if not self._threads[name]:
                        del self._threads[name]

        def work() -> None:
            try:
                with unattended():
                    said = held.run(getattr(guest, question), ctx)
            except BaseException as exc:  # noqa: BLE001 — a panel that ends its thread is one that failed
                failed = {"found": "a busca falhou: {kind}", "carded": "o cartão falhou: {kind}"}.get(
                    question, "o resumo falhou: {kind}")
                said = held.run(guest.lost, question, held.run(tr, failed, kind=type(exc).__name__))
            ended()
            asked.set_result(said)
        thread = threading.Thread(target=work, daemon=True, name=f"quenching-panel-{guest.id}")
        try:
            thread.start()
        except RuntimeError:        # no thread left: say so now, and ask again next time
            ended()
            asked.set_result(guest.lost(question, partial=True))
        return asked

    def _answer_of(self, guest: Guest, asked: Future, until: float, question: str = "answers") -> tuple:
        """What `guest` answered by `until`. One that did not still opens: its screen says how its own reads go."""
        try:
            return asked.result(max(0.0, until - time.monotonic()))
        except Late:
            return guest.lost(question, text=tr("não respondeu em {n} s", n=f"{GUEST_WAIT:g}"), partial=True)

    @staticmethod
    def _described(panel: Panel) -> dict:
        """The declaration of a core panel in the language of the request. A guest's words are its own."""
        said = panel.describe()
        if isinstance(panel, Guest):
            return said
        return {**said, "title": tr(said["title"]), "source": tr(said["source"]),
                "links": [{**link, "title": tr(link["title"])} for link in said["links"]]}

    def frame(self) -> dict:
        """The shell with nothing counted yet: no verb and no lock, so the page draws its navigation at
        once while `shell` reads the store."""
        ctx = self.context()
        rows = [{**self._described(panel), "summary": {"state": "unknown", "waiting": 0, "text": "",
                                                       "source": tr(panel.source), "reason": ""}}
                for panel in self.panels]
        return {**self._frame(ctx, rows), "inbox": [], "today": [], "cards": [], **self._denied()}

    def _frame(self, ctx: PortalContext, rows: list[dict]) -> dict:
        found = brand.read(self.root)
        sections, titles = self.mounted.sections, self.mounted.titles
        # the core's panels come first in a section an extension shares
        rows.sort(key=lambda p: (sections.index(p["section"]), "extension" in p, p["order"], p["id"]))
        # what the project says now, which may no longer be what the page was drawn in
        declared = language.Language(self.language) if self.language else language.read(self.root)
        return {"language": {"code": declared.code, "refused": bool(declared.problem)},
                "project": ctx.project, "root": self._place(), "sections": list(sections),
                **({"section_titles": dict(titles)} if titles else {}),
                "read_only": ctx.read_only, **self._refresh_state(),
                "brand": {"name": found.name, "logo": "/brand/logo" if found.logo else ""},
                "store": getattr(self.store, "name", "") or "", "panels": rows}

    def shell(self) -> dict:
        ctx = self.context()
        rows, inbox, today = [], [], []
        until = time.monotonic() + GUEST_WAIT
        asked = [(guest, self._ask(guest)) for guest in self.mounted.panels]
        carded = [(guest, self._ask(guest, "carded")) for guest in self.mounted.panels if guest.offers("card")]
        cards = []
        with self.lock, self._one_read():
            for panel in self.panels:
                if isinstance(panel, Guest):
                    continue
                summary = self._summary(panel, ctx)
                rows.append({**self._described(panel), "summary": summary})
                if summary["state"] != "unknown":
                    for kept, answer in ((inbox, panel.inbox), (today, panel.today)):
                        try:
                            kept.extend(item.payload() for item in answer(ctx))
                        except Exception:  # noqa: BLE001 — a failing list drops that panel's items only
                            pass
                    if any(item["unread"] for item in inbox if item["panel"] == panel.id):
                        summary["partial"] = True
                    if type(panel).card is not Panel.card:
                        cards.extend(self._card(panel, ctx))
        for guest, question in asked:
            summary, items, events = self._answer_of(guest, question, until)
            rows.append({**guest.describe(), "summary": summary})
            inbox.extend(items)
            today.extend(events)
        for guest, question in carded:
            if (card := self._answer_of(guest, question, until, "carded")) is not None:
                cards.append(card)
        # the single queue: heaviest state first, then oldest; what was not read comes after what waits
        inbox.sort(key=lambda i: (i["unread"], -weight(i["state"]), i.get("since") or "", i["panel"], i["id"]))
        today.sort(key=lambda e: e["at"], reverse=True)
        denied = self._denied()
        for item in inbox:
            if f"{item['panel']}/{item['action'].get('write')}" in denied.get("denied", {}):
                item["action"] = {}
        return {**self._frame(ctx, rows), "inbox": inbox, "today": today[:MAX_TODAY], "cards": cards,
                **self._store_read(), **self._unsent(ctx), **denied}

    @staticmethod
    def _card(panel: Panel, ctx: PortalContext) -> list[dict]:
        """The card of a core panel, none or one; one that fails says why."""
        blank = {"panel": panel.id, "title": tr(panel.title), "rows": [], "unread": "", "note": ""}
        try:
            card = panel.card(ctx)
            if card is None:
                return []
            return [{**blank, "title": card.title, "rows": [row.payload() for row in card.rows], "unread": card.unread}]
        except Exception as exc:  # noqa: BLE001 — one panel's failure costs its own card
            return [{**blank, "unread": tr("o cartão falhou: {kind}", kind=type(exc).__name__)}]

    def search(self) -> dict:
        """The items the panels list for the search, the core's first, and in `unread` what was not searched."""
        ctx = self.context()
        until = time.monotonic() + GUEST_WAIT
        asked = [(guest, self._ask(guest, "found")) for guest in self.mounted.panels if guest.offers("search")]
        items, unread = [], []
        with self.lock, self._one_read():
            for panel in self.panels:
                if isinstance(panel, Guest) or type(panel).search is Panel.search:
                    continue
                try:
                    if why := panel.available(ctx):
                        unread.append({"panel": panel.id, "what": tr(panel.title), "why": str(why)})
                        continue
                    said = panel.search(ctx)
                    items.extend(item.payload() for item in said.items)
                    unread.extend({"panel": panel.id, "what": what, "why": ""} for what in said.unread)
                except Exception as exc:  # noqa: BLE001 — one panel's failure costs its own items
                    unread.append({"panel": panel.id, "what": tr(panel.title),
                                   "why": tr("a busca falhou: {kind}", kind=type(exc).__name__)})
        for guest, question in asked:
            listed, lost = self._answer_of(guest, question, until, "found")
            items.extend(listed)
            unread.extend(lost)
        return {"items": items, "unread": unread}

    def _denied(self) -> dict:
        """`{"denied": …}` while the person is refused one of the panels' writes, else {}. The answer is the write's own
        `guard`, asked once per action, or the host's; a read-only portal offers no write of the core, so it asks
        nothing. An extension's writes are always judged, because they may run where the core only reads."""
        guard = getattr(self.lender, "guard", None)
        asked: dict[str, str] = {}

        def who(action: str) -> str:
            """Who may take `action`, "" when the person may."""
            if action not in asked:
                _warning, refusal = guard(action, self.root)
                asked[action] = "" if not refusal else tr(" ou ").join(refusal.get("allowed") or ()) or (
                    tr("nenhum papel") if "allowed" in refusal else
                    tr("ninguém enquanto a política de papéis de {file} não puder ser lida", file=refusal["config"])
                    if "config" in refusal else tr("ninguém enquanto a configuração não é lida"))
            return asked[action]

        denied, closed = {}, {guest: self.writes_blocked(guest) for guest in (False, True)}
        for panel in self.panels:
            guest = isinstance(panel, Guest)
            if closed[guest] and not guest:
                continue
            for name, write in panel.writes().items():
                if closed[guest] or guest and self._ungranted(write):
                    missing = [tr("ninguém: este portal só lê") if closed[guest]
                               else tr("quem o anfitrião do portal autorizar")]
                else:
                    missing = [who(a) for a in (write.action, *write.also) if guard and a in ACTIONS and who(a)]
                if missing:
                    denied[f"{panel.id}/{name}"] = tr(" e ").join(dict.fromkeys(missing))
        return {"denied": denied} if denied else {}

    def _refresh_state(self) -> dict:
        read = getattr(self.lender, "refresh_state", None)
        return read(self.root) if read else {"refreshing": False, "refreshedAt": None}

    def _unsent(self, ctx: PortalContext) -> dict:
        """`{"unsent": …}` while writes of this clone are not on the remote and this portal may send them."""
        read = getattr(self.lender, "send_state", None)
        state = read(self.root) if read and not ctx.read_only else None
        return {"unsent": state} if state else {}

    def _read(self, panel_id: str, name: str, query: dict, headers: dict):
        panel = self.panel(panel_id)
        read = None if panel is None else panel.reads().get(name)
        if read is None:
            return _error(404, "sp-portal-not-found", f"no read {name} on panel {panel_id}")
        try:
            if isinstance(panel, Guest):
                answer = plain(read(self.context(guest=True), query))
                return _validated(headers, {**answer, **self._denied()} if isinstance(answer, dict) else answer)
            with self.lock, self._one_read():
                answer = read(self.context(), query)
                if isinstance(answer, dict):
                    answer = {**answer, **self._store_read(), **self._denied()}
                return _validated(headers, answer)
        except Refused as refused:
            return _refusal(refused)
        except FAILURES as exc:  # noqa: BLE001 — see `_broke`
            return self._broke(panel, name, exc)

    @staticmethod
    def _broke(panel: Panel, name: str, exc: BaseException) -> tuple[int, dict, bytes]:
        """The answer of an extension's read or write that failed, without its message, which may quote a credential.
        A failure of the core goes on to who called the server."""
        if not isinstance(panel, Guest):
            raise exc
        tell(f"panel {panel.id}: {name}", exc)
        return _error(500, "sp-portal-failure", f"the panel failed: {type(exc).__name__}")

    def _once(self, route: tuple[str, str], run: Callable[[], object], data: dict, guest: bool) -> dict:
        """The body `run` answers with, run once per `form_key`, the one a creation form carries: the same key with the
        same body answers what the first write answered, so sending again after a lost response creates nothing. Kept in
        memory, apart for each caller, and called under the lock of the panel. A refusal that wrote nothing is not kept."""
        key = data.get("form_key")
        if not isinstance(key, str) or not 0 < len(key) <= 100:
            return _payload(run(), guest)
        kept, sent = (self._who(), route, key), hashlib.sha256(json.dumps(data, sort_keys=True).encode()).digest()
        if (written := self._written.get(kept)) is not None:
            return self._replay(kept, sent, *written)
        try:
            answer = run()
        except Refused as refused:
            if not refused.extra.get("created"):
                raise
            said = _again(refused)
            created = said.extra.get("created", [])
            self._keep(kept, sent, said, created if isinstance(created, list) else [created])
            raise _again(said) from None
        try:        # it wrote: an answer that cannot be sent is kept as the failure it is
            payload = _payload(answer, guest)
            text = _encoded(payload)
        except FAILURES as exc:
            self._keep(kept, sent, Refused(500, "sp-portal-failure", f"the panel failed: {type(exc).__name__}"), [])
            raise
        self._keep(kept, sent, text, [payload["spec"]] if payload.get("spec") else [])
        return payload

    def _replay(self, key: tuple, sent: bytes, before: bytes, status: int, made: list) -> dict:
        """The answer of a form that was already written: the first one, or that it is no longer kept."""
        ids = "#" + ", #".join(map(str, made))
        if sent != before:
            raise Refused(409, "sp-portal-key-reused",
                          tr("este formulário já criou a {ids} com outro texto, e nada mais foi gravado: abra-a para "
                             "editar, ou feche o formulário e abra de novo para criar outra", ids=ids) if made else
                          tr("este formulário já foi gravado com outro texto, e nada mais foi gravado: abra-a para "
                             "editar, ou feche o formulário e abra de novo para criar outra"), {"created": made})
        held = self._answered.get(key)
        if held is None or isinstance(held[1], Refused) and held[3] != spoken():     # kept in the words of another page
            code, message = "sp-portal-answer-dropped", tr(
                "este formulário já criou a {ids}, e nada mais foi gravado agora: a resposta do primeiro envio não está "
                "mais guardada", ids=ids) if made else tr(
                "este formulário já foi gravado, e nada mais foi gravado agora: a resposta do primeiro envio não está "
                "mais guardada")
            if status != 200:
                raise Refused(status, code, message, {"created": made})
            return {"ok": True, **({"spec": made[0]} if made else {}), "code": code, "message": message}
        if isinstance(held[1], Refused):
            raise _again(held[1])
        return json.loads(held[1])

    def _keep(self, key: tuple, sent: bytes, answer: bytes | Refused, made: list) -> None:
        """Keep that the form of `key` was written, and what it created when that is small; apart from it the text of
        its answer, unless it is over the ceiling by itself."""
        status, text = (answer.status, _refusal(answer)[2]) if isinstance(answer, Refused) else (200, answer)
        size, made = len(text), made if len(_encoded(made)) <= MAX_MADE else []
        # the person's own oldest goes first, whatever they sent it with
        ceilings = [(None, MAX_KEYS, MAX_KEYS_BYTES)] if key[0] is None else \
            [(key[0][0], MAX_KEYS_EACH, MAX_KEYS_BYTES_EACH), (None, MAX_KEYS_ALL, MAX_KEYS_BYTES)]
        with self._keeping:
            self._written[key] = sent, status, made
            if all(size <= most for _, _, most in ceilings):
                self._answered[key] = sent, answer, size, spoken()
            for ceiling in ceilings:
                self._cut(*ceiling)

    def _cut(self, person: str | None, count: int, size: int) -> None:
        """Drop the oldest forms of `person` (everybody's when None) while they are more than `count`, then the oldest
        texts of the ones left while they are more than `size` bytes. A form still running is not here yet."""
        keys = [key for key in self._written if person is None or key[0][0] == person]
        gone = max(0, len(keys) - count)
        for key in keys[:gone]:
            del self._written[key]
            self._answered.pop(key, None)
        texts = [key for key in keys[gone:] if key in self._answered]
        held = sum(self._answered[key][2] for key in texts)
        for key in texts:
            if held <= size:
                return
            held -= self._answered.pop(key)[2]

    def _write(self, panel_id: str, name: str, data: dict):
        panel = self.panel(panel_id)
        action = None if panel is None else panel.writes().get(name)
        if action is None:
            return _error(404, "sp-portal-not-found", f"no write {name} on panel {panel_id}")
        guest = isinstance(panel, Guest)
        if refused := guest and self._ungranted(action):
            return _error(403, *refused)
        warning = None
        # a core write checks its further actions itself; an extension's has them checked here
        for named in (action.action, *(action.also if guest else ())):
            if self.lender is None or named not in ACTIONS:
                continue
            said, refusal = self.lender.guard(named, self.root)
            warning = warning or said
            if refusal:
                return _json(403, {"ok": False, **{k: v for k, v in refusal.items() if k != "exit"}})
        try:
            with panel.writing if guest else self.lock:
                payload = self._once((panel_id, name), lambda: action.run(self.context(guest), data), data, guest)
        except Refused as refused:
            return _refusal(refused)
        except FAILURES as exc:  # noqa: BLE001 — see `_broke`
            return self._broke(panel, name, exc)
        finally:
            if self.caller_of is None:
                self._send()        # a refused write may have written part of it
        return _json(200, {**payload, **({"roles": warning} if warning else {})})


def _joined(headers) -> dict[str, str]:
    """The headers of a request by name. A repeated one is all its values, never one of them chosen: a name a proxy
    added after the one the browser sent is then nobody's."""
    joined: dict[str, str] = {}
    for name, value in headers.items():
        name = name.lower()
        joined[name] = value if name not in joined else joined[name] + ("; " if name == "cookie" else ", ") + value
    return joined


def _malformed(headers) -> bool:
    """Whether a line of the headers was not read as one. The parser then stops, and what came after it is no header any
    more: a name the proxy added there would be missing. An empty line made of a lone CR leaves no defect, only the rest.
    What the parser says of the body is not judged: it never had one."""
    if any(not isinstance(defect, _OF_THE_BODY) for defect in getattr(headers, "defects", ())):
        return True
    rest = getattr(headers, "get_payload", str)()
    if isinstance(rest, list) and headers.get_content_maintype() == "message":     # a message inside, empty by itself
        return any(part.keys() or _malformed(part) for part in rest)
    return bool(rest)


def respond(request, method: str, handle) -> None:
    """Answer one HTTP request with `handle`'s tuple; an exception is a JSON 500, never a dropped connection, and its
    message is told to nobody. A header that cannot be read refuses the request before `handle` sees it."""
    try:
        length = int(request.headers.get("Content-Length") or 0)
    except ValueError:
        length = -1
    malformed = _malformed(request.headers)
    unread = max(0, length if malformed else length - MAX_BODY - 1)
    # what stays unread would be parsed as the next request of a kept connection
    closing = malformed or unread > 0 or length > MAX_BODY or bool(request.headers.get("Transfer-Encoding"))
    if length < 0:
        request.close_connection = True
        status, headers, payload = _error(400, "sp-portal-bad-length", "Content-Length is not a size")
    elif malformed:
        status, headers, payload = _error(400, "sp-portal-bad-header", "a line of the headers cannot be read")
    else:
        body = request.rfile.read(min(length, MAX_BODY + 1)) if length else b""
        try:
            status, headers, payload = handle(method, request.path, _joined(request.headers), body)
        except FAILURES as exc:  # noqa: BLE001 — named in the answer and on stderr
            tell(method, exc)
            status, headers, payload = _error(500, "sp-portal-failure", f"the portal failed: {type(exc).__name__}")
    try:
        request.send_response(status)
        for key, value in headers.items():
            request.send_header(key, value)
        request.send_header("Content-Length", str(len(payload)))
        if closing:
            request.send_header("Connection", "close")
            request.close_connection = True
        request.end_headers()
        if method != "HEAD":
            request.wfile.write(payload)
        if unread:
            _drain(request, unread)
    except ConnectionError:
        request.close_connection = True


def _drain(request, unread: int) -> None:
    """Read off what is left of a refused body: closing over unread bytes resets the connection, and the client
    loses the answer."""
    connection = getattr(request, "connection", None)
    if connection is not None:
        connection.settimeout(1)
    try:
        left = min(unread, MAX_DRAIN)
        while left > 0 and (got := request.rfile.read(min(left, 65536))):
            left -= len(got)
    except OSError:
        pass


class _Lines:
    """What a request is read from while its headers are: it notes a line that a bare LF or a bare CR ends. The parser
    takes both in silence, and two of them end the headers before the ones a proxy adds."""

    def __init__(self, rfile) -> None:
        self.rfile, self.bare = rfile, False

    def readline(self, limit: int = -1) -> bytes:
        line = self.rfile.readline(limit)
        self.bare = self.bare or bool(line) and (not line.endswith(b"\r\n") or b"\r" in line[:-2])
        return line


def make_server(root: str, host: str = "127.0.0.1", port: int = 0, read_only: bool = False, *,
                store=None, lender=None, token: str | None = None, extensions: Iterable[Extension] = (),
                core: Iterable[str] | None = None, language: str | None = None):
    """A bound, not yet serving `ThreadingHTTPServer` carrying its `Portal` as `.portal`: loopback, one reader."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    portal = Portal(root, token or secrets.token_urlsafe(24), store=store, lender=lender,
                    read_only=read_only, host=host, extensions=extensions, core=core, language=language)

    class Handler(BaseHTTPRequestHandler):
        server_version = "quenching-portal"
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True      # headers and body leave in two writes

        def parse_request(self) -> bool:
            lines = self.rfile = _Lines(self.rfile)
            try:
                read = super().parse_request()
            finally:
                self.rfile = lines.rfile
            if read and lines.bare:
                self.headers.defects.append(errors.InvalidHeaderDefect("a bare LF or CR ends a line"))
            return read

        def _run(self, method: str) -> None:
            respond(self, method, portal.handle)

        def do_GET(self): self._run("GET")
        def do_HEAD(self): self._run("HEAD")
        def do_POST(self): self._run("POST")
        def do_PUT(self): self._run("PUT")
        def do_DELETE(self): self._run("DELETE")

        def log_message(self, *args):  # quiet: the URL is the only thing worth printing
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    portal.port = server.server_address[1]
    server.portal = portal
    return server


def url_of(portal: Portal) -> str:
    shown = portal.host if ":" not in portal.host else f"[{portal.host}]"
    return f"http://{shown}:{portal.port}/?nonce={portal.nonce}"


def cmd_serve(args) -> int:
    as_json = bool(args.json)
    host = args.host
    if not is_loopback(host):
        return refuse({"code": "sp-serve-host", "exit": 2,
                       "message": f"the portal binds loopback only; '{host}' is refused"}, as_json)
    if assets_dir() is None:
        return refuse({"code": "sp-portal-assets", "exit": 2,
                       "message": "the portal assets (assets/portal/shell) are not installed"}, as_json)
    lender = borrow(STORE)
    if lender is None:
        return refuse({"code": "portal-no-store", "exit": 2,
                       "message": "the portal reads the specs store, and the quenching-specs "
                                  "module is not enabled here"}, as_json)
    from quenching.common.config import find_repo_root
    root = find_repo_root(os.getcwd())
    with unattended():
        store, err = lender.open_store(root)
    if err:
        return refuse({"exit": 2, **err}, as_json)
    try:
        server = make_server(root, host, args.port, bool(args.read_only), store=store, lender=lender)
    except (OSError, OverflowError) as exc:
        return refuse(bind_refusal(host, args.port, exc), as_json)
    lender.serve_in_background(root, store)
    portal = server.portal
    url = url_of(portal)
    why = portal.writes_blocked()
    emit(as_json, {"ok": True, "url": url, "host": host, "port": portal.port, "root": root,
                   "backend": getattr(store, "name", ""), "writable": not why,
                   "readOnlyReason": why},
         f"quenching portal — {root} ({getattr(store, 'name', '')}) — "
         f"{'read-write' if not why else 'read-only: ' + why}\n{url}\nCtrl-C to stop")
    stdout().flush()        # the verb's own stream when `cq specs serve` started it
    lender.warm(root, store)
    if args.open:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return OK
