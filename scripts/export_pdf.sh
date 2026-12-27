#!/usr/bin/env bash
# 生成大作业报告的 docx 与 PDF。
#
#   ./scripts/export_pdf.sh [输出目录]
#
# 默认输出到仓库同级的「报告产出/」。PDF 走 pandoc → HTML → 无头 Edge，
# 不走 Word：Word 导出的 PDF 有约 10% 汉字的 ToUnicode 映射错误
# （文→⽂、行→⾏ 等，落到康熙部首区码位），看着对但搜不到、复制出来是错的，
# 查重系统抽文本也会受影响。docx 的文本层是正常的，所以 docx 仍由 pandoc 直接出。
set -euo pipefail

export LANG="${LANG:-en_US.UTF-8}"
export LC_ALL="${LC_ALL:-en_US.UTF-8}"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/docs/大作业报告_合并稿.md"
OUT="${1:-$(dirname "$ROOT")/报告产出}"
EDGE="/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"

[ -f "$SRC" ] || { echo "找不到 $SRC，先跑 python scripts/assemble_report.py"; exit 1; }
command -v pandoc >/dev/null || { echo "缺 pandoc：brew install pandoc"; exit 1; }
mkdir -p "$OUT"

# macOS 没有 python，只有 python3；项目依赖在 pyenv/ 虚拟环境里
if [ -x "$ROOT/pyenv/bin/python" ]; then PY="$ROOT/pyenv/bin/python"
elif command -v python3 >/dev/null; then PY=python3
else echo "找不到 python3"; exit 1; fi

echo "[1/3] 装配合并稿"
(cd "$ROOT" && "$PY" scripts/assemble_report.py)

echo "[2/3] pandoc → docx / html"
pandoc "$SRC" -o "$OUT/EvoMiner_大作业报告.docx" \
  --toc --toc-depth=3 -V lang=zh-CN --resource-path="$ROOT:$ROOT/docs"
pandoc "$SRC" -o "$OUT/report.html" \
  --standalone --toc --toc-depth=3 --embed-resources \
  --css="$ROOT/docs/report.css" \
  --metadata title="EvoMiner：面向 Python 开源项目的演化挖掘与契约化符号执行缺陷检测平台" \
  --resource-path="$ROOT:$ROOT/docs"

echo "[3/3] 无头 Edge → PDF"
[ -x "$EDGE" ] || { echo "找不到 Edge：$EDGE"; exit 1; }
"$EDGE" --headless --disable-gpu --no-pdf-header-footer \
  --virtual-time-budget=30000 \
  --print-to-pdf="$OUT/EvoMiner_大作业报告.pdf" \
  "file://$OUT/report.html" 2>&1 | grep -v '^\[' || true

rm -f "$OUT/report.html"
echo
ls -la "$OUT"
