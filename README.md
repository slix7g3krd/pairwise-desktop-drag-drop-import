# pairwise-desktop-drag-drop-import

## 领域

应用开发

## 主题

拖放导入层级计数与落盘读取

## 说明

拖拽按深度计数、冲突按重命名策略、读取按落盘完成。

## 目录

- `desktop/__init__.py`
- `desktop/dropimport.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_dropimport.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
