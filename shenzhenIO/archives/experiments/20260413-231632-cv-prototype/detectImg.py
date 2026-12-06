import cv2

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from cv import const, utils
from storage.data_paths import DATA_ROOT

utils.load_templates()
img = cv2.imread(str(DATA_ROOT / "test-images/20260413-230614-qq.png"))
img_gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

# =========================
# 主识别逻辑
# =========================
results = []

for r in range(const.rows):
    row_result = []
    for c in range(const.cols):
        x = const.start_x + c * (const.size + const.gap_x)
        y = const.start_y + r * (const.size + const.gap_y)
        tile = img_gray[y:y + const.size, x:x + const.size]
        name = utils.match_tile(tile)
        row_result.append(name)
    results.append(row_result)

print("\n识别结果：\n")
for row in results:
    print("\t".join(row))


status, discr = utils.check_valid(results)
print(discr)
