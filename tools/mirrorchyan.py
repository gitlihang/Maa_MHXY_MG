"""桌面包与 Mirror 酱发布工作流共用的 RID 配置。"""

import json
import os
import re
from pathlib import Path


LEGACY_RID = "Maa_MHXY_MG"


def desktop_rids():
    mfaa = os.getenv("MIRROR_RID_MFAA", "").strip() or LEGACY_RID
    mxu = os.getenv("MIRROR_RID_MXU", "").strip()
    # 即便 MFAA 迁走，旧版 MFAA 仍会查询原 RID，不能把它分给 MXU。
    if mxu.casefold() in {mfaa.casefold(), LEGACY_RID.casefold()}:
        raise ValueError("MIRROR_RID_MXU 必须使用独立 RID，不能与当前或历史 MFAA 共用")
    for rid in (mfaa, mxu):
        if rid and not re.fullmatch(r"[\w.-]+", rid):
            raise ValueError("Mirror 酱 RID 格式错误，请检查 MIRROR_RID_MFAA / MIRROR_RID_MXU")
    return {"MFAA": mfaa, "MXU": mxu}


def install_interface(target: Path, version: str, ui: str):
    source = Path(__file__).resolve().parents[1] / "interface.json"
    interface = json.loads(source.read_text(encoding="utf-8"))
    interface["version"] = version
    rid = desktop_rids()[ui]
    if rid:
        interface["mirrorchyan_rid"] = rid
        interface["mirrorchyan_multiplatform"] = True
    else:
        # MXU 直接使用 Mirror 返回的 URL，不会再按 -MXU 后缀筛选。
        interface.pop("mirrorchyan_rid", None)
        interface.pop("mirrorchyan_multiplatform", None)
        print("MXU: MIRROR_RID_MXU is unset, in-app updates disabled.")
    target.write_text(json.dumps(interface, ensure_ascii=False, indent=4), encoding="utf-8")


if __name__ == "__main__":
    for ui, rid in desktop_rids().items():
        print(f"{ui.lower()}={rid}")
