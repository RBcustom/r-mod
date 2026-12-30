"""The newest version of the mod from this repository's releases: download, and the check that it was made by us.

update.r5 is one line with our signature (RSA-3072, PKCS #1 v1.5, SHA-256, in hex) and then a recipe (tools/make_mod_card.py).
The private key never leaves the computer that makes the updates, so nobody else can make the program accept something. A fork needs its own SITE and KEY.
"""
import hashlib
import json
import os
import ssl
import sys
import urllib.error
import urllib.request

RELEASES = "https://github.com/RBcustom/r-mod/releases"
SITE = RELEASES + "/latest/download/"
LIMIT = 4_000_000
KEY = int("A6EE7794535B6AB6FC5AD1E367A568BB8BC942D1DB3EC77ECA09005ABE02C17B0B001FE80FCB8E3E688BCF5AFD7DEBAA76CC8F8EFBE8A664ABEFD08B3A7D5769384067B82C4D7062F1B5AD32D6AC38ACB53F6556D29CBF34B1B7965B201D8F118A74576058554E1C5AA786CA64BD50C1A63E0B189C7249727A7ABB9691F25636542D11C2E4DEB402B49C9174FE1CF0A8CD41895EF471C58CDAE8E54CBC02092F8AFBC2AB052B3F80F8AEBAE9FC0A72BF6985764E485E7A6FADE27E14251B86170DBCF47E97893C66A87D48C39D1E85444D36DAB7EDA31A10AF7B7D469FD7A01A3E689926049BC485CCC432C10E7D104DA7039A2D066E0D2AA842EBC9F14CDDA5AD9405C3A147A61835214722C41C3D05DAA9FBC9721240D2E5E63D118ABE9FBA02D94B30A79FC9C57B6444C07C4FB41BE9C13E55F94FB61487B4A8CF78FA86916FC67CDD9F9515221D6A8A0A1DFEA33B5A01C522F80E22623D66892577A8A6BBE8A48B12887A783F2BD014FB05B93326AD7C7010A2FA6439164A4B613E505CA9", 16)
SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")


class Offline(Exception):
    """No update now; the text says why."""


def opened(data):
    """The recipe in an update file, if the signature is ours."""
    line, _, body = data.partition(b"\n")
    size = (KEY.bit_length() + 7) // 8
    want = b"\x00\x01" + b"\xff" * (size - 3 - len(SHA256) - 32) + b"\x00" + SHA256 + hashlib.sha256(body).digest()
    try:
        signature = bytes.fromhex(line.decode("ascii"))
    except ValueError:
        signature = b""
    if len(signature) != size or pow(int.from_bytes(signature, "big"), 65537, KEY).to_bytes(size, "big") != want:
        raise Offline("The update on GitHub is not genuine or is damaged, so it was not used.")
    return json.loads(body)


def certificates():
    """A packed Python on a Mac does not know where the system keeps its certificates."""
    return ssl.create_default_context(cafile="/etc/ssl/cert.pem") if sys.platform == "darwin" else None


def download():
    request = urllib.request.Request(SITE + "update.r5", headers={"User-Agent": "R5-mod-card"})
    try:
        with urllib.request.urlopen(request, timeout=15, context=certificates()) as answer:
            data = answer.read(LIMIT + 1)
    except urllib.error.HTTPError as e:
        raise Offline(f"GitHub gave an unexpected answer ({e.code}).") from None
    except OSError:
        raise Offline("GitHub can't be reached.") from None
    if len(data) > LIMIT:
        raise Offline("The update on GitHub is not genuine or is damaged, so it was not used.")
    return data


class Updates:
    """The newest version we have: the last update in the program's folder, or the one in the program."""

    def __init__(self, home, bundled):
        self.file = home / "update.r5"
        self.recipe = bundled
        try:
            self.take(self.file.read_bytes())
        except (OSError, Offline):
            pass

    def take(self, data):
        """Use an update if it is newer; never go back to an older one."""
        recipe = opened(data)
        if recipe["version"] > self.recipe["version"]:
            self.recipe = recipe
            return True
        return False

    def check(self):
        """Fetch the newest version; True if it is newer than what we had."""
        data = download()
        newer = self.take(data)
        if newer:
            self.file.parent.mkdir(parents=True, exist_ok=True)
            new = self.file.with_suffix(".new")
            new.write_bytes(data)
            os.replace(new, self.file)
        return newer
