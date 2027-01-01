"""Extractor for public Yandex Disk files and folders"""

from .common import Extractor, Message
from .. import text

API = "https://cloud-api.yandex.net/v1/disk/public/resources"


def safe(name):
    return "_" if name.strip() in ("", ".", "..") else name


class YandexdiskExtractor(Extractor):
    category = "yandexdisk"
    subcategory = "share"
    root = "https://disk.yandex.com"
    directory_fmt = ("{category}", "\fE path")
    filename_fmt = "{filename}.{extension}"
    archive_fmt = "{id}"
    pattern = (r"(?:https?://)?((?:disk\.(?:360\.)?yandex\.[a-z.]+|yadi\.sk)"
               r"/[di]/([\w-]+))(/[^?#]+)?")
    example = "https://disk.yandex.com/d/ID"

    def api(self, endpoint="", **params):
        params["public_key"] = "https://" + self.groups[0]
        data = self.request_json(API + endpoint, params=params, fatal=False)
        if "error" in data:
            raise self.exc.AbortExtraction(
                f"{data['error']}: {data.get('description')}")
        return data

    def listing(self, path):
        offset = 0
        while True:
            page = self.api(path=path, limit=200, offset=offset,
                            sort="name")["_embedded"]
            yield from page["items"]
            offset += len(page["items"])
            if not page["items"] or offset >= page["total"]:
                return

    def file(self, item, path, remote):
        data = text.nameext_from_name(safe(item["name"]))
        data.update(path=path, id=item["resource_id"], size=item.get("size"))
        # links from the listing expire during long folder downloads
        return Message.Url, self.api("/download", **remote)["href"], data

    def items(self):
        _, key, sub = self.groups
        sub = text.unquote(sub or "").rstrip("/")
        params = {"path": sub} if sub else {}
        item = self.api(limit=0, **params)
        base = [f"{safe(item['name'])} ({key})"]

        if item["type"] == "file":
            yield Message.Directory, "", {"path": base, "id": key}
            yield self.file(item, base, params)
            return

        pending = [(base, sub or "/")]
        while pending:
            path, remote = pending.pop()
            files = []
            for entry in self.listing(remote):
                if entry["type"] == "dir":
                    pending.append(
                        (path + [safe(entry["name"])], entry["path"]))
                else:
                    files.append(entry)
            if not files:
                continue
            yield Message.Directory, "", {"path": path, "id": key}
            for entry in files:
                yield self.file(entry, path, {"path": entry["path"]})

        # extract.sh only gets the last directory, so finish at the top
        yield Message.Directory, "", {"path": base, "id": key}
