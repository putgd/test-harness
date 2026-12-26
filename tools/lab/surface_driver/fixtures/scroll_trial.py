"""Private comparisons of the image a single scrolling operation actually saved."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat

from tools.lab import dolphin_window
from tools.lab.map_suite.proof import proves
from ..api import RecipeBlocked
from .checks_keyring import check_profile, require


def admit(ctx, trials, *, single=False):
    """The comparison controller and lab checks use different job-name lengths."""
    try:
        dolphin_window.pod()
        settings = json.loads(Path("/lab-test/settings.json").read_text())
        names = settings["recipes"].split(",")
        require(ctx.host == "container" and ctx.placement == "native" and ctx.destination == "local"
                and not ctx.red and not ctx.profile.get("guest") and settings.get("red") is False
                and ctx.desktop == settings["profile"] and ctx.recipe is trials.get(ctx.recipe.name)
                and (not single or names == [ctx.recipe.name])
                and ctx.recipe.name in names and len(names) == len(set(names)) and set(names) <= trials.keys()
                and os.getuid() == os.geteuid() == 1000 and not os.path.lexists("/var/run/secrets/kubernetes.io/serviceaccount")
                and ctx.target.physical.config.get("transport") == "local"
                and ctx.target.physical.config.get("host") == "127.0.0.1"
                and ctx.target.physical.config.get("vnc_port") == 5900,
                "expected only the named scrolling checks in a local desktop job")
    except (KeyError, TypeError, ValueError, OSError, AttributeError) as error:
        raise RecipeBlocked("cannot verify the disposable Plasma checks job") from error
    check_profile(ctx)


def archive(s):
    """Check the private resident again after the fixture restart."""
    ctx = s.ctx
    check_profile(ctx)
    doc = ctx.call("settings.get")["document"]
    root = Path(s.scope.root) / "out"
    require(doc["actions"]["scroll"]["destination"] == "local"
            and doc["archive"]["root"] == str(root) and doc["archive"]["keepUploads"] is True
            and doc["archive"]["folders"] == dict.fromkeys(("images", "videos", "text", "other"))
            and root.resolve(strict=True) == root and root.is_dir() and root.stat().st_uid == os.getuid()
            and not (root / "images").is_symlink(), "expected the private local image archive")
    return root / "images"


def saved(s):
    """Bind the pixels to this operation, local History, timestamp and hash before decoding."""
    from PIL import Image
    ctx, view = s.ctx, s.view
    result = view.get("result") or {}
    digest = result.get("sha256")
    ctx.expect(s.id and view.get("id") == view.get("operationId") == s.id
               and result.get("id", s.id) == s.id
               and isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest),
               "the finished operation identifies its saved image")
    folder = archive(s)

    def row():
        for item in ctx.call("history.list", {"limit": 5})["records"]:
            local = item.get("local") or {}
            if (item.get("operationId") == s.id and item.get("sha256") == digest
                    and item.get("uploadStatus") == "local_only" and local.get("status") == "saved"):
                return local["path"]

    path = Path(ctx.wait(row, "History saved this operation locally", timeout=20))
    require(path.parent == folder and path.resolve(strict=True) == path, "unexpected local image path")
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
            and 0 < info.st_size <= 64 * 1024**2 and info.st_mtime >= s.asked,
            "expected one fresh bounded local image")
    with path.open("rb") as stream:
        data = stream.read(info.st_size + 1)
    ctx.expect(len(data) == info.st_size and hashlib.sha256(data).hexdigest() == digest,
               "History bytes match the capture checksum")
    with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
        require(image.width <= 1920 and image.height <= 30000 and image.width * image.height <= 1620 * 30000,
                "image exceeds the private scoring budget")
        ctx.expect(image.mode in ("RGB", "RGBA") and
                   ("A" not in image.getbands() or image.getchannel("A").getextrema() == (255, 255)),
                   "the saved PNG is opaque")
        picture = image.convert("RGB")
    s.keep("saved", picture)
    ctx.note(f"History local_only, verified sha256 {digest}")
    return picture


def verdict(s, what, errors):
    # Empty names deliberately grant no map claims. Only the stable assertion
    # and the evidence writer's actual PNG digest go into the comparison.
    ctx = s.ctx
    with proves(ctx, (), what, "saved"):
        s.expect(not errors, what, ", ".join(errors))
