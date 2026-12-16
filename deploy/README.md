# 在阿里云 ECS 上运行演示版

这是 Ubuntu 单机部署示例，尚未在 ECS 上实测。假设服务器已有 Git、Python 3.13 和 venv、systemd、Nginx，并已为自己的域名配置 DNS 和有效的 HTTPS 证书。示例使用普通账号和同名用户组 `rag`。网页通过 Nginx 提供，应用只接受本机连接。安全组只向网站访客开放 TCP 80 和 443，管理端口仅允许自己的管理地址，勿开放 8501。

## 1. 首次准备代码和密码

请管理员事先为 `rag` 准备可写的空目录 `/srv/my_agent`。以下命令以 `rag` 账号执行。私有仓库需先给这个账号配置只读拉取权限。

```bash
git clone https://github.com/LOAFER288/my_agent.git /srv/my_agent
cd /srv/my_agent
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
umask 077
cp -n .env.example .env
chmod 600 .env
nano .env
```

在编辑器里填写长随机密码 `APP_PASSWORD`，不要留空或填 `change-me`。管理员密码 `ADMIN_PASSWORD` 留空会关闭日志入口，需要看日志时使用另一个独立的随机密码。保持 `ALLOW_LOCAL_DEMO=0`，服务启动时也会强制关闭本地免密模式。不要把密码写进 Git、命令行或服务文件。

模型密钥按需填入，暂时不用的密钥请清空示例值。只查固定表格可以不使用密钥。

## 2. 从仓库中的数据建库

```bash
.venv/bin/python -m deploy.check
.venv/bin/python init_db.py
.venv/bin/python scripts/load_data.py
.venv/bin/python ingest.py --no-vectors
.venv/bin/python evaluation/smoke.py --bm25-only
```

以上步骤可在不调用付费模型的情况下初始化表格和关键词索引。若要启用向量检索，在配置好 DashScope 密钥并确认调用费用后运行 `.venv/bin/python ingest.py --vectors`。文献回答还需 DeepSeek 密钥。Git 可以恢复知识库源数据，历史提问和反馈需要单独备份。

## 3. 启动服务和 HTTPS

以下命令用有 sudo 权限的管理账号执行。先检查服务文件，确认目录与账号符合自己的实际配置。

```bash
cd /srv/my_agent
sudo install -m 644 deploy/my-agent.service /etc/systemd/system/my-agent.service
sudo systemctl daemon-reload
sudo systemctl enable --now my-agent
sudo systemctl status my-agent --no-pager
curl -fsS http://127.0.0.1:8501/_stcore/health
sudo install -m 644 deploy/my-agent.conf /etc/nginx/conf.d/my-agent.conf
sudo nano /etc/nginx/conf.d/my-agent.conf
```

把 `rag.example.com` 全部换成自己的域名，并确认两个证书路径与实际证书一致。确保 Nginx 主配置在 `http` 内引入了这个目录。检查通过后再加载配置。

```bash
sudo nginx -t && sudo systemctl reload nginx
ss -ltn | grep ':8501'
```

## 4. 如何确认可用

1. 在服务器确认健康检查返回 `ok`，8501 只监听 `127.0.0.1`。如果启动失败，用 `sudo journalctl -u my-agent -n 40 --no-pager` 在本机查看错误。
2. 从另一台电脑打开自己的 HTTPS 网址，确认浏览器证书正常，登录前看不到问答页。用普通密码登录后查询“已获批的 PCSK9 靶向药物有哪些？”，核对本项目数据中仅一条记录，并确认没有“系统日志”页签。
3. 若设置了管理员密码，另开无痕窗口验证管理员可以看日志。不要在公开演示中展示访客提问。
4. 修改密码后执行 `sudo systemctl restart my-agent`，用新的浏览器会话重新验证。升级版本前先停服备份数据库、向量库和配置，再按需要更新依赖、装载数据和索引。
