# Ollama 本地模型工作台

## 启动

进入 `ollama_web_app` 项目目录后运行：

```powershell
python run.py
```

安装依赖：

```powershell
python -m pip install -r requirements.txt
```

网页应用通过 Ollama HTTP API 工作，不需要在本机安装 PyTorch 或 CUDA。
当前 LangGraph 图负责模型生成与流式输出；附件解析、聊天记录和现有网页 API 保持原样，
后续可在图中逐步增加分类、工具调用或人工确认节点。

## 模块

- `main.py`、`__main__.py`：命令行参数和服务启动。
- `server.py`：HTTP 路由、聊天请求及 Ollama 接口。
- `agent_flow.py`：LangGraph 聊天流程入口；通过自定义流事件保持 Ollama 回复的逐 token SSE 输出。
- `auth.py`：注册、登录和会话认证。
- `chats.py`：聊天记录读写。
- `database.py`：SQLite 初始化与迁移。
- `attachments.py`：代码/文本日志、PDF/Office 文档、ZIP/TAR/GZIP 等压缩包，以及 PCAP/PCAPNG 和常见可执行二进制文件的静态摘要。
- `config.py`：路径和应用配置。
- `static/openai_chat.html`：网页结构。
- `static/styles.css`：网页样式与浅色/暗黑主题。
- `static/app.js`：前端交互逻辑。

默认监听 `127.0.0.1:8000`，可通过 `--host`、`--port` 和 `--ollama-url`
调整，也支持 `OLLAMA_WEB_HOST`、`OLLAMA_WEB_PORT` 和 `OLLAMA_URL` 环境变量。

聊天附件支持常见文本系统日志（如 `.log`、`.syslog`）、ZIP/TAR/GZIP/BZIP2/XZ
压缩文件，以及 `.pcap`、`.pcapng`、`.cap` 流量抓包。压缩包仅提取其中的文本日志和抓包文件；
抓包会整理为最多 2,000 条数据包的协议、地址和端口摘要。单个附件仍限制为 10 MB，
压缩内容限制为 40 MB，提取文本限制为 100,000 个字符。

也支持 PHP、Java、C/C++、C#、Go、Python、JavaScript/TypeScript、HTML/CSS 等常见源码和脚本文件。
Windows、Linux、macOS 及 Android 的常见可执行文件/程序包（如 PE、ELF、Mach-O、APK、JAR）
不会被运行；模型接收的是格式识别、有限的程序包目录和最多 100 条可打印字符串摘要。

## git操作

切换分支 git checkout main

拉取： git pull origin main

提交:
git checkout dev
git pull：在提交代码之前需要先拉取代码

git add .
git add 文件名1 文件名2 …

git commit -m ""
git commit 文件名 -m “提交代码备注”

推送：git push origin main

合并代码 git merge main

检查一下是否合并成功，是否有冲突 git status

查看分支 git branch

git branch -a