# 部署与域名

127.0.0.1 只能本机访问。要让外网通过域名打开，需要一台公网可达的机器（云服务器或 PaaS）+ 域名解析到它 + HTTPS 反向代理。

## 方式一：自己的云服务器 + 域名（企业内/长期用推荐）

```bash
git clone https://github.com/jimmysummer079-cmyk/ontology-os.git
cd ontology-os
docker build -t ontology-os .
docker run -d --name ontology-os -p 8765:8765 \
  -e ONTOLOGY_OS_TOKEN='<换成强随机令牌>' \
  -v ontology-data:/data ontology-os
```

域名 A 记录指向服务器公网 IP，再用 Caddy 自动 HTTPS 反代（Caddyfile 一行）：

```text
ontology.example.com {
    reverse_proxy 127.0.0.1:8765
}
```

多用户用 `ONTOLOGY_OS_TOKENS` JSON 按角色发令牌，见 docs/rest-auth.md。非回环监听未配令牌时服务拒绝启动，这是防裸奔设计。

## 方式二：PaaS（最快拿到公网域名）

Render / Railway / Fly.io 等支持 Dockerfile 部署：连 GitHub 仓库、设环境变量 `ONTOLOGY_OS_TOKEN`，平台给一个 `*.onrender.com` 之类子域名，可再绑自有域名。注意 SQLite 数据在容器磁盘，平台重启可能丢数据，正式用需挂持久卷或迁 PostgreSQL（ROADMAP 阶段3）。

## 方式三：Cloudflare Tunnel（自己电脑/内网机器出网）

机器上跑服务后用 cloudflared 把本地端口映射到自有域名，无需公网 IP，HTTPS 由 Cloudflare 终结。适合演示，不适合长期生产（机器关机即下线）。

## Windows EXE（内网验证）

GitHub Actions `Build Windows EXE` 在 windows-latest 上用 PyInstaller 打单文件
`ontology-os.exe`（含 static/sdk/docs），产物在 Actions 运行页的
`ontology-os-windows-exe` artifact 下载。双击即启动 8765；
内网部署先 `set ONTOLOGY_OS_TOKEN=长密码` 再启动，绑 0.0.0.0，
访问 `http://<本机IP>:8765/?token=<令牌>`；不设令牌仅本机演示。
数据库落在 EXE 同目录 `data/ontology.db`。
