from pathlib import Path

ASSETS = Path(__file__).resolve().parent / "assets"
REFERENCE_IMAGE = ASSETS / "ref.png"
EMPTY = "--"

start_x = 122  # 左上角起点X
start_y = 314  # 左上角起点Y

size = 27  # 小方块边长（重点调这个）
gap_x = 125  # 横向间距
gap_y = 4  # 纵向间距

rows = 5
cols = 8

SAVE_FLAG = True  # False=只画框调试，True=保存图片

output_dir = ASSETS / "tiles"
template_dir = output_dir
threshold = 0.7  # 可调

RUN_PY_SOLVER = False
