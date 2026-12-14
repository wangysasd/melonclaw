"""跨增量识别凭据，仅暂存可能构成凭据的后缀，不缓冲普通正文。"""

import re

from melonclaw.core.credentials import is_secret_field_name
from melonclaw.output.formatting import sanitize_text

# 等待最后一个标识符，未知供应商也可能在下一帧补上 _TOKEN。
_SUFFIXES = {word[:i] for word in ("token", "key", "secret", "password", "passwd", "authorization", "cookie", "api", "private", "access", "hmac") for i in range(len(word) + 1)}
_KEY = r"[a-zA-Z0-9_-]{1,96}"
_START = re.compile(rf"""(?i)(?P<key>{_KEY})["']?\s*[:=]\s*|(?P<scheme>\b(?:bearer|basic))\s+""")
_KEY_TAIL = re.compile(rf"""(?P<key>{_KEY})["']?\s*$""")
_TOKEN_TAIL = re.compile(r"\b(?:(?:sk|pk|tvly|gh[pousr]|glpat|xox[bpar])-|AKIA|LTAI)[A-Za-z0-9_-]*$")
_URL_TAIL = re.compile(r"""[a-zA-Z][a-zA-Z0-9+.-]{0,15}:(?:/|//[^\s/"']*)?$""")
_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_PEM_TAIL = re.compile(r"-----BEGIN [A-Z0-9 -]{0,64}$")
_END = re.compile(r"[\s,;}\]]")
_AUTH_END = re.compile(r"[\r\n,;}\]]")


class StreamingRedactor:
    def __init__(self) -> None:
        self.pending = ""
        self.discard: str | None = None

    def feed(self, value: str, *, final: bool = False) -> str:
        if self.discard is not None:
            if self.discard in {"", "\n"}:
                end = (_AUTH_END if self.discard == "\n" else _END).search(value)
                closing = end.start() if end else -1
            else:
                closing = value.find(self.discard)
            if closing < 0:
                return ""
            value = value[closing:]
            self.discard = None
        self.pending += value
        cut = len(self.pending)
        incomplete = None
        for match in _START.finditer(self.pending):
            key = (match["key"] or "").lower()
            if not (match["scheme"] or is_secret_field_name(match["key"]) or key == "cookie"):
                continue
            rest = self.pending[match.end():]
            quote = rest[:1] if rest[:1] in {"'", '"'} else ""
            terminator = _AUTH_END if key in {"authorization", "cookie"} else _END
            closed = (re.match(rf"{quote}(?:\\.|[^{quote}\\])*{quote}", rest)
                      if quote else terminator.search(rest))
            if not rest or not closed:
                cut = min(cut, match.start())
                incomplete = match, quote
                break
        token = _TOKEN_TAIL.search(self.pending) or _URL_TAIL.search(self.pending)
        if token and not final:
            cut = min(cut, token.start())
        if not final:
            key_tail = _KEY_TAIL.search(self.pending)
            if key_tail and ((key_tail.end("key") == len(self.pending) and (
                                     "_" not in key_tail["key"] or key_tail["key"].lower().endswith(("_api", "_private", "_access", "_hmac"))
                                     or key_tail["key"].lower().rsplit("_", 1)[-1] in _SUFFIXES))
                             or is_secret_field_name(key_tail["key"])
                             or key_tail["key"].lower() in {"bearer", "basic"}):
                cut = min(cut, key_tail.start())
        pem = _PEM.search(self.pending)
        if pem and not re.search(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----", self.pending[pem.end():]):
            if final or len(self.pending) - pem.start() > 16384:
                result = sanitize_text(self.pending[:pem.start()]) + "<redacted>"
                self.pending = ""
                if not final:
                    self.discard = "\0"
                return result
            cut = min(cut, pem.start())
        elif not final and (tail := _PEM_TAIL.search(self.pending)):
            cut = min(cut, tail.start())
        if incomplete and (final or len(self.pending) - incomplete[0].end() > 4096):
            match, quote = incomplete
            result = sanitize_text(self.pending[:match.start()]) + self.pending[match.start():match.end()] + quote + "<redacted>"
            self.pending = ""
            if not final:
                self.discard = quote or ("\n" if key in {"authorization", "cookie"} else "")
            return result
        if token and final:
            tail = token[0]
            if "://" in tail:
                authority = tail.partition("://")[2]
                if ":" in authority and "@" not in authority and not authority.partition(":")[2].isdigit():
                    self.pending = self.pending[:token.start()] + tail.partition("://")[0] + "://<redacted>"
            elif _TOKEN_TAIL.fullmatch(tail):
                self.pending = self.pending[:token.start()] + "<redacted-token>"
        if token and len(self.pending) - token.start() > 4096:
            result = sanitize_text(self.pending[:token.start()]) + "<redacted-token>"
            self.pending = ""
            if not final:
                self.discard = ""
            return result
        if final:
            cut = len(self.pending)
        result, self.pending = self.pending[:cut], self.pending[cut:]
        return sanitize_text(result)
