"""Extractor for public https://mega.nz/ files and folders"""

import base64
import json
import random
import time

from Cryptodome.Cipher import AES

from .common import Extractor, Message
from .. import text

QUOTA_EXCEEDED = -17

ERRORS = {
    -2: "Invalid link",
    -9: "File or folder not found",
    -11: "Access denied",
    -16: "Link is no longer available (owner blocked)",
    -18: "Temporarily unavailable, try again later",
}


def b64(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def safe(name):
    return "_" if name.strip() in ("", ".", "..") else name


class MegaExtractor(Extractor):
    category = "mega"
    root = "https://mega.nz"
    directory_fmt = ("{category}", "\fE path")
    filename_fmt = "{filename}.{extension}"
    archive_fmt = "{id}"

    def api(self, payload, **params):
        while True:
            params["id"] = random.randrange(10**9)
            data = self.request_json(
                "https://g.api.mega.co.nz/cs",
                method="POST", params=params, json=[payload])
            if isinstance(data, list):
                data = data[0]
            if data != QUOTA_EXCEEDED:
                break
            self.wait_for_quota()
        if isinstance(data, int):
            raise self.exc.AbortExtraction(
                ERRORS.get(data, f"Mega API error {data}"))
        return data

    def wait_for_quota(self, seconds=None):
        seconds = text.parse_int(seconds) or 3600
        self.log.warning(
            "Transfer quota exceeded, resuming in %d minutes",
            seconds // 60 + 1)
        time.sleep(seconds + 60)

    def attributes(self, data, key):
        raw = AES.new(key, AES.MODE_CBC, bytes(16)).decrypt(b64(data))
        if not raw.startswith(b'MEGA{"'):
            raise ValueError("wrong decryption key")
        return json.loads(raw[4:].rstrip(b"\0"))

    def file_key(self, raw):
        if len(raw) != 32:
            raise ValueError("invalid file key")
        return bytes(a ^ b for a, b in zip(raw[:16], raw[16:])), raw[16:24]

    def file(self, name, key, nonce, payload, params, **extra):
        info = self.api(payload, **params)

        # The downloader has no decryption hook, so wrap the response body
        def decrypt(response):
            if response.status_code == 509:
                left = response.headers.get("X-MEGA-Time-Left")
                response.close()
                self.wait_for_quota(left)
                # a returned URL restarts the request, resuming the .part file
                return self.api(payload, **params)["g"]
            offset = 0
            if response.status_code == 206:
                offset = int(response.headers["Content-Range"]
                             .split()[1].split("-")[0])
            cipher = AES.new(key, AES.MODE_CTR, nonce=nonce,
                             initial_value=offset // 16)
            cipher.decrypt(bytes(offset % 16))
            iter_content = response.iter_content
            response.iter_content = lambda *args: map(
                cipher.decrypt, iter_content(*args))
            return True

        data = text.nameext_from_name(safe(name))
        data.update(extra, size=info["s"], _http_validate=decrypt,
                    _http_expected_status=(509,))
        return Message.Url, info["g"], data


class MegaFileExtractor(MegaExtractor):
    subcategory = "file"
    pattern = (r"(?:https?://)?(?:www\.)?mega(?:\.co)?\.nz/"
               r"(?:file/|#!)([\w-]{8})[#!]([\w-]{43})")
    example = "https://mega.nz/file/ID#KEY"

    def items(self):
        handle, key = self.groups
        key, nonce = self.file_key(b64(key))
        payload = {"a": "g", "g": 1, "ssl": 2, "p": handle}
        info = self.api(payload)
        name = self.attributes(info["at"], key)["n"]
        path = [f"{name} ({handle})"]
        yield Message.Directory, "", {"path": path, "id": handle}
        yield self.file(name, key, nonce, payload, {},
                        path=path, id=handle)


class MegaFolderExtractor(MegaExtractor):
    subcategory = "folder"
    pattern = (r"(?:https?://)?(?:www\.)?mega(?:\.co)?\.nz/"
               r"(?:folder/|#F!)([\w-]{8})[#!]([\w-]{22})"
               r"(?:(?:/folder/|/file/|[!?])([\w-]{8}))?")
    example = "https://mega.nz/folder/ID#KEY"

    def items(self):
        handle, key, target = self.groups
        share = AES.new(b64(key), AES.MODE_ECB)
        nodes = self.api({"a": "f", "c": 1, "r": 1}, n=handle)["f"]
        root = nodes[0]["h"]

        children = {}
        tree = {}
        for node in nodes:
            try:
                keys = dict(k.split(":") for k in node["k"].split("/"))
                raw = share.decrypt(b64(
                    keys.get(root) or next(iter(keys.values()))))
                if node["t"] == 0:
                    node["key"], node["nonce"] = self.file_key(raw)
                else:
                    node["key"] = raw
                node["name"] = self.attributes(node["a"], node["key"])["n"]
            except Exception as exc:
                self.log.warning("Skipping node %s (%s)", node["h"], exc)
                continue
            tree[node["h"]] = node
            if node["h"] != root:
                children.setdefault(node["p"], []).append(node)

        start = tree.get(target or root)
        if start is None:
            raise self.exc.NotFoundError("file or folder")

        base = [f"{safe(start['name'])} ({target or handle})"]
        if start["t"] == 0:
            pending = [(base, [start])]
        else:
            pending = [(base, children.get(start["h"], ()))]

        while pending:
            path, entries = pending.pop()
            files = [n for n in entries if n["t"] == 0]
            pending.extend(
                (path + [safe(n["name"])], children.get(n["h"], ()))
                for n in entries if n["t"] == 1)
            if not files:
                continue
            yield Message.Directory, "", {"path": path, "id": handle}
            seen = set()
            for node in files:
                name = node["name"]
                if name.lower() in seen:
                    name = f"{node['h']} {name}"
                seen.add(name.lower())
                yield self.file(
                    name, node["key"], node["nonce"],
                    {"a": "g", "g": 1, "ssl": 2, "n": node["h"]},
                    {"n": handle}, path=path, id=node["h"])
