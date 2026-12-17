# AGENTS.md — 写字机上位机

Windows 10/11，Python 3.10。本目录是通过串口控制一台淘宝写字机（GRBL 固件）的本地 Tkinter 软件。

## 文档分工

- `README.md`：只写最终用户的操作说明（启动、界面参数、使用流程、常见问题），不写开发/构建信息
- `AGENTS.md`：开发说明（目录、调试、架构、机器事实、注意事项）
- `doc/如何控制设备.md`：串口协议、G 代码形态、发送流程、保护机制、分页/换纸
- `doc/如何进行渲染.md`：排版、物理页映射、Canvas 绘制、进度与刷新时机
- `doc/整体设计思路.md`：模块划分、数据流、关键设计决策
- `doc/NOTICE.txt`：第三方数据来源与许可

改代码/界面/参数默认值时同步更新对应文档。

## 运行与调试

- 目录：根目录 `README.md`、`AGENTS.md`；`tools/` 打包脚本（`打包.bat`、`build.py`）；`src/` 源码+数据（app.py、engine.py、sender.py、settings.json、data/、serial/）；`doc/` 文档与许可；`build/` 只放打包输出（`写字机上位机.exe`、`_internal/`、`settings.json`、`NOTICE.txt`）
- 启动：普通使用直接双击 `build\写字机上位机.exe`；开发调试用 `python srcpp.py`（或 `pythonw srcpp.py` 无控制台，运行中的进程名是 `pythonw`）
- 快速自检（不开窗）：

  ```bash
  cd src && python -c "from app import App; a=App(); a.update(); a.refresh_preview(); a.update(); print(len(a._layout.strokes), len(a._gcode_lines), a.v_info.get()); a.destroy()"
  ```
  重新打包：`build\打包.bat` 或 `python build\build.py`（内部调 PyInstaller：`--paths src`、`--add-data "src/data;data"`、`"src/serial;serial"`，先输出到 `.temp/pyi/` 再搬到 `build/`，自动拷 `src/settings.json` 和 `doc/NOTICE.txt`，清理 `.temp`）
- 注意：串口独占。软件连着机器（COM8）时外部脚本打不开端口，需要先关掉软件（`Stop-Process -Name pythonw -Force` 或关掉 `写字机上位机.exe`）再测试。
- 依赖：Tkinter（Python 自带）+ customtkinter + 项目内置 `src/serial/`（pyserial 3.5）

## 机器事实（本机 BtWriter，换机器需重新确认）

- 固件：Grbl_ESP32 1.3a；USB 串口 CH340，**COM8 @ 115200**（本机；换电脑端口号会变）
- 界面已省端口/波特率：`_pick_port()` 按 上次端口（`settings.json` 的 `port`）→ COM8 → 其余串口 的顺序，用 `GrblSender.probe_grbl()` 逐个探测（不拉 DTR/RTS，读启动横幅或发 `?` 收 `<...>` 状态行）；都探测不到返回 `None`，`toggle_connect()` 弹“未找到机器”
- 行程 `$130/$131/$132=300`，`$100-$102=80`，最大进给 `$110/$111=12000`
- **Z 轴带弹簧、默认抬起**：Z=0 抬笔，Z 正方向向下压笔；落笔 `G1 Z5 F速度`，抬笔 `G1 Z0 F速度`（Z5 的 5 可调深/浅）
- 左右两页：界面有“左右翻转”复选框（`v_flip_pages`，存 `settings.json` 的 `flip_pages`，默认 true）。勾选时：`_physical_page()` 奇数页左页正放、偶数页右页倒放；发送偶数物理页时坐标取反 (x,y)->(-x,-y)；“从右页开始”（`v_start_right`，存 `start_right`，兼容旧 `flip`）可见，勾选后第 1 页留空、`_page_index` 从第 2 页开始。不勾选时：所有页都正放（坐标不取反）、不插入空白页，“从右页开始”复选框隐藏（`_sync_flip_visibility`）。`_draw_preview()` 始终左右两页并排、正向绘制，左上标注“左页 · 正放”，右上标注根据 `_flip_enabled()` 显示“右页 · 倒放 / 右页 · 正放”
- 坐标：原点在第一行文字下方横线开头（第一行基线起点），X 向右、Y 向上；行基线 `0, -line_h, -2*line_h…`
- 每次“书写”（原“发送到机器”）会自动发 `G92 X0 Y0 Z0` 把笔当前位置设为原点，所以用户习惯：笔头放第一行横线开头 → 点书写 → 确认
- 速度滑块 10–100%，100% = `$110/$111`（12000 mm/min）；同一速度用于书写/抬笔/落笔，空移 = 书写速度 ×2.5 封顶 12000
- 分页：内容超出 `area_h/line_h` 行数自动分页，界面有上一页/下一页；`send_job()` 发送当前页，`_on_done()` 成功后若还有下一页会停止并弹出自定义对话框 `_ask_next_page()`（继续/取消），点“继续”切到下一页并调用 `send_job(confirm=False)` 直接写下一页
- 写完自动抬笔空移到已写最后一行下方横线的开头（`engine.park_point()`：`(0, -行数×line_h)`）；若已写到纸张最后一行（`lines >= int(area_h/line_h)`）则回原点 `(0, 0)`，最后 `M2`
- 已写入机器 EEPROM 的参数（不属于本目录，换电脑/换机器要重设）：
  - `$1=100`（空闲断使能 ms；原 25。**`$1=255` 在 GRBL 中是永久保持使能**，会让弹簧顶不回）
  - `$11=0.02`（原 0.01，拐角偏离）
  - `$120=2000`、`$121=2000`（原 1200；试过 3000 用户嫌太快且机器晃）

## 架构

- `src/app.py`：customtkinter（CTk）GUI，圆角卡片+分段切换。右侧资源区有内容视图（`content_frame` + `txt`）和渲染视图（`render_frame` + `canvas`），顶部悬浮 `view_bar` 切换（`show_view("content"|"render")`）；`_read_settings()` 从控件读取 `LayoutSettings/GcodeSettings`；`refresh_preview()` 生成路径并更新画布；`send_job()` 自动 G92 后调 `sender.send_job()` 后台发送；`_load_settings()/_save_settings()` 读写 `settings.json` 记忆参数。详细流程见 `doc/如何进行渲染.md` 与 `doc/如何控制设备.md`
- `src/engine.py`：`GlyphEngine`（汉字 medians + Hershey Script `scripts.jhf`（英文/数字/标点））、`layout_text_pages()`（多页排版，`layout_text()` 返回第一页）、`park_point()`、`strokes_to_gcode()`、`estimate_minutes()`
- `src/sender.py`：`GrblSender` 串口封装，逐行发送每行等 `ok`，探测/状态/暂停/继续/停止
- `send_job` 的 `on_progress/on_done` 目前通过 `self.after(0, ...)` 从串口线程回调 Tk（本环境可用；若出现无响应可改为队列轮询）
- 字体：只有内置单线楷体（下拉框唯一选项）；手写字体骨架化、系统字体轮廓描边及其数据已移除
- 手写抖动：`LayoutSettings.jitter`（0~1）控制 `layout_text()` 里按固定种子生成的每字位置/旋转/缩放/字距/基线漂移/笔画微抖；`GcodeSettings.rhythm` 控制每条笔画 F 的轻微变化；两者都由界面“抖动”滑块（`jitter_pct`）设置，界面刷新预览和发送用同一份结果
- 手动分页：`layout_text_pages()` 先把单独一行的 `---` 预处理成换页符 `\f`，循环中遇到它调用 `page_break()` 强制结束当前页并开新页（不产生空行）；界面“插入分页”按钮在光标所在行后插入一行 `---`
- 全角标点在汉字数据中不存在，`engine.PUNCT_FALLBACK` 映射到 Hershey 标点
- 界面参数是“行数”不是行高：`_read_settings()` 里 `line_h = area_h / lines`；`settings.json` 迁移时旧 `line_h` 会换算成 `lines`
- `src/settings.json`（打包版在 exe 同目录）自动生成/更新，记录区域宽高、行数（`lines`）、字体占比、速度、抖动强度（jitter_pct）、上次连接端口；删除即恢复默认
- 打包：`tools/build.py` 调 PyInstaller onedir，输出直接放 `build/`（无子目录名），排除 `publish/` 命名；`build/` 需包含 `settings.json`、`NOTICE.txt`
- GitHub Actions 发布：`.github/workflows/release.yml` 在推送 `v*` 标签或手动发布 Release 时，于 `windows-latest` 上用 build.py 打包并上传 `ink_stroke-windows-x64.zip` 到 Release；发版流程：改版本/提交后 `git tag v1.0.0 && git push origin v1.0.0`（或在 GitHub 网页新建 Release），等 Action 跑完即可下载 zip

## 数据与许可

- `src/data/medians.json.gz`：Make Me a Hanzi（Arphic Public License）
- `src/data/scripts.jhf`：Hershey Script 手写单线字体（宽松许可）
- 详见 `doc/NOTICE.txt`

## 历史与注意事项

- 曾出过撞机：原因是旧版没有设零直接按绝对坐标移动。现有保护：发送前自动 `G92`、连接时读 `$130/$131` 校验路径是否超行程；不要移除这些保护
- 预览顶部保留一个完整行高（`y_top=line_h`、总高=`area_h`），否则第一行会显得贴边、行高不一致
- 修改默认字体/速度/落笔深度时同步更新 `src/app.py` 控件默认值、`engine.GcodeSettings` 默认值和 `README.md`
- 测试黄金路径：示例文本 3 行、区域 180×250、行高 10、字体占比 80%、速度 50% → 54 段笔画、G 代码以 `G1 Z0 F6000` 开头、`G1 X0 Y0 F12000` + `M2` 结尾（随默认参数/文本变化，仅作参考）
