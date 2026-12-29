#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""assets/ 의 UI 리소스를 cs_assets.py(내장 사본)로 다시 만든다.

배포 빌드(release.yml)는 `pyinstaller ... main.py` 로 --add-data 없이
만들어진다. 그래서 히어로 배너와 아이콘 PNG 를 cs_assets.py 모듈에
zlib+base64 로 담아 두고, main.py 가 assets/ 폴더가 없는 실행(번들 exe)
에서는 내장 사본을 읽는다.

사용법:
  python scripts/embed_assets.py

assets/hero_obsidian.png 또는 assets/icons_png/*.png 를 바꾼 뒤 실행하면
cs_assets.py 가 갱신된다. 아이콘 PNG(64px, 흰색+알파)는 assets/icons/*.svg
(Lucide, ISC)에서 만들어 둔 것을 쓴다. (SVG→PNG 변환에는 resvg_py 가
필요하며 개발 환경에서만 쓴다. 배포 exe 에는 포함되지 않는다.)
"""
import base64
import glob
import os
import zlib


def enc(data: bytes) -> str:
    b = base64.b64encode(zlib.compress(data, 9)).decode("ascii")
    return "\n".join('    "%s"' % b[i:i + 100] for i in range(0, len(b), 100))


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    hero_path = os.path.join(root, "assets", "hero_obsidian.png")
    icons = sorted(glob.glob(os.path.join(root, "assets", "icons_png",
                                          "*.png")))
    if not os.path.isfile(hero_path) or not icons:
        raise SystemExit("assets/hero_obsidian.png 또는 "
                         "assets/icons_png/*.png 가 없습니다.")
    lines = []
    lines.append("# -*- coding: utf-8 -*-")
    lines.append('"""CS-A UI 리소스 내장 사본 (자동 생성).')
    lines.append("")
    lines.append("PyInstaller 빌드에 --add-data 로 assets/ 폴더를 넣지 못하는 경우에도")
    lines.append("히어로 배너와 아이콘을 쓸 수 있도록 같은 파일을 zlib+base64 로 담아 둔다.")
    lines.append("원본 파일은 assets/ 폴더에 있으며, 개발 실행에서는 assets/ 를 먼저 읽는다.")
    lines.append("생성: scripts/embed_assets.py (assets/ 가 바뀌면 다시 만든다).")
    lines.append('"""')
    lines.append("import base64")
    lines.append("import zlib")
    lines.append("")
    lines.append("")
    lines.append("def _d(chunks):")
    lines.append('    return zlib.decompress(base64.b64decode("".join(chunks)))')
    lines.append("")
    lines.append("")
    hero = open(hero_path, "rb").read()
    lines.append("_HERO_PNG_B64 = (")
    lines.append(enc(hero))
    lines.append(")")
    lines.append("")
    lines.append("_ICON_PNG_B64 = {")
    for path in icons:
        name = os.path.splitext(os.path.basename(path))[0]
        data = open(path, "rb").read()
        lines.append('    "%s": (' % name)
        lines.append(enc(data))
        lines.append("    ),")
    lines.append("}")
    lines.append("")
    lines.append("_CACHE = {}")
    lines.append("")
    lines.append("")
    lines.append("def hero_png_bytes():")
    lines.append('    """히어로 배너 PNG 원본 바이트."""')
    lines.append('    if "hero" not in _CACHE:')
    lines.append('        _CACHE["hero"] = _d(_HERO_PNG_B64)')
    lines.append('    return _CACHE["hero"]')
    lines.append("")
    lines.append("")
    lines.append("def icon_png_bytes(name):")
    lines.append('    """아이콘 PNG(64px, 흰색+알파) 원본 바이트. 없으면 None."""')
    lines.append("    if name in _CACHE:")
    lines.append("        return _CACHE[name]")
    lines.append("    chunks = _ICON_PNG_B64.get(name)")
    lines.append("    if not chunks:")
    lines.append("        return None")
    lines.append("    data = _d(chunks)")
    lines.append("    _CACHE[name] = data")
    lines.append("    return data")
    lines.append("")
    lines.append("")
    lines.append("def icon_names():")
    lines.append("    return sorted(_ICON_PNG_B64.keys())")
    lines.append("")
    out = os.path.join(root, "cs_assets.py")
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    print("wrote", out, os.path.getsize(out), "bytes,",
          len(icons), "icons")


if __name__ == "__main__":
    main()
