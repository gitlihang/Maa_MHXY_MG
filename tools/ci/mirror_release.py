"""按 Release 中的实际桌面包生成上传矩阵，上传前核对包内配置。"""

import json
import re
import sys
import tarfile
import zipfile
from pathlib import Path

from tools.mirrorchyan import desktop_rids


def desktop_packages(release):
    tag = release["tagName"]
    if release["isDraft"] or not re.fullmatch(r"v\d+\.\d+\.\d+(?:-[\w.-]+)?", tag):
        raise ValueError("需要已发布的版本标签")
    assets = {asset["name"] for asset in release["assets"]}
    packages = []
    for ui, rid in desktop_rids().items():
        if not rid:
            continue
        for os_name, ext in (("win", "zip"), ("linux", "tar.gz"), ("macos", "tar.gz")):
            for arch in ("x86_64", "aarch64"):
                filename = f"Maa_MHXY_MG-{os_name}-{arch}-{tag}-{ui}.{ext}"
                if filename in assets:
                    packages.append(dict(ui=ui, rid=rid, os=os_name, arch=arch, filename=filename))
    return packages


def verify_package(path: Path, tag: str, rid: str):
    # 只读根目录配置，不解压或执行发布包。tar 由 tar -C <dir> . 生成。
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            interface = json.loads(archive.read("interface.json"))
            names = archive.namelist()
    else:
        with tarfile.open(path, "r:gz") as archive:
            interface = json.load(archive.extractfile("./interface.json"))
            names = archive.getnames()
    roots = {name.removeprefix("./").split("/")[0] for name in names}
    expected = "maafw" if path.name.endswith(("-MXU.zip", "-MXU.tar.gz")) else "runtimes"
    if roots & {"maafw", "runtimes"} != {expected}:
        raise ValueError(f"{path.name} 的运行库目录与 GUI 不符，预期为 {expected}")
    if interface.get("version") != tag or interface.get("mirrorchyan_rid") != rid:
        raise ValueError(f"{path.name} 包内版本或 RID 不符，请用正确的仓库变量重新打包")


if __name__ == "__main__":
    if sys.argv[1] == "plan":
        release = json.load(sys.stdin)
        packages = desktop_packages(release)
        print(f"tag={release['tagName']}")
        print(f"packages={json.dumps(packages)}")
    elif sys.argv[1] == "verify":
        verify_package(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
    else:
        raise SystemExit("Expected plan or verify")
