# pairwise-desktop-drag-drop-import

## 领域

应用开发

## 主题

拖放导入层级计数与落盘读取

## 说明

拖拽按深度计数、冲突按重命名策略、读取按落盘完成。

## 目录

- `desktop/__init__.py`
- `desktop/dropimport.py`：15 个函数的拖放导入实现（纯标准库，IO/时钟均可注入）
- `tests/test_dropimport.py`：15 个参数化契约用例
- `tests/test_behaviors.py`：六个缺陷修复点与流水线的行为用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

## 六个修复点与对应函数

| 缺陷 | 修复 | 函数 |
| --- | --- | --- |
| 子元素上反复 enter/leave，遮罩闪烁 | 拖拽按深度计数（enter +1 / leave -1，下限 0，终结事件归零） | `drp_depth_count` |
| 文件夹按单文件路径处理，数量为零却显示已添加 | 文件夹递归展开为真实文件列表（真实路径或虚拟树） | `drp_folder_expand` |
| 同名文件覆盖写入，只剩一个 | 冲突按重命名策略生成 `name (1).ext`，绝不覆盖 | `drp_conflict_rename` |
| 失焦后系统取消拖拽，应用卡在接收态 | 会话在 drop/dragend/取消/blur 时终结并复位遮罩 | `drp_session_end` |
| 大文件未落盘就读到零字节 | 轮询 `(size, mtime)` 连续稳定后再读取，带超时 | `drp_read_after_flush` |
| 遮罩无视指针位置全屏遮挡 | 仅指针命中放置目标矩形且深度 > 0 时显示遮罩 | `drp_overlay_hit` |

状态：全部用例通过（契约 15 + 行为 25）。
