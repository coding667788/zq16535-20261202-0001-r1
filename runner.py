"""隔离模式（python -I -B）下的测试入口。

-I 会把当前工作目录移出 sys.path，因此这里显式把本脚本所在目录（项目根）
加入 sys.path，再以编程方式发现并运行 tests 包内的全部用例。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

if __name__ == "__main__":
    suite = unittest.TestLoader().discover("tests")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(1 if (result.failures or result.errors) else 0)
