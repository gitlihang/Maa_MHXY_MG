from pathlib import Path

import shutil

root_dir = Path(__file__).parent.parent

# root_dir / "MaaCommonAssets" / "OCR" / "ppocr_v4" / "zh_cn",

def configure_ocr_model():
    shutil.copytree(
        
        root_dir / "MaaCommonAssets" / "OCR" / "ppocr_v6" / "small",
        root_dir / "resource" / "base" / "model" / "ocr",
        dirs_exist_ok=True,
    )


if __name__ == "__main__":
    configure_ocr_model()
