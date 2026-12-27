# 在阿里云 ECS 上运行演示版

2026-12-17 已在一台阿里云 ECS 上实际部署并验收：Ubuntu 24.04.5，2 核、1.7 GB 内存、40 GB 系统盘，已建 2 GB swap 与普通账号 `rag`，代码放在 `/srv/my_agent`。服务 `my-agent` 由 systemd 守护，当前采用**演示直连**方式监听 `0.0.0.0:8501`（没有域名和证书，走 HTTP），本机健康检查返回 `ok`，公网访问与登录页均返回 200，池内有 553 条向量索引（上传自已建好的 `chroma_db/`）。

> **安全提示**：当前 8501 端口对 `0.0.0.0/0` 开放且为明文 HTTP，只适合短期演示。演示结束后请在阿里云安全组删除这条规则或限制来源 IP；如果要长期对外使用，按第 5 节改成“只监听本机 + Nginx + HTTPS”。

## 1. 准备服务器与代码

以下以有 sudo 权限的账号执行。首次准备时可先建 `rag` 账号并加 swap（1.7 GB 内存安装依赖时容易内存不足）：

```bash
adduser rag
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
apt-get update && apt-get install -y python3-venv python3-pip git
```

把仓库 `main` 分支的代码传到服务器。本次部署是在本机打包后上传，不含 `.env`、数据库和向量库：

```bash
# 在本机仓库目录执行
git archive --format=tar.gz -o my_agent.tar.gz main
scp my_agent.tar.gz root@<ECS公网IP>:/tmp/

# 在服务器执行
mkdir -p /srv/my_agent
tar -xzf /tmp/my_agent.tar.gz -C /srv/my_agent
chown -R rag:rag /srv/my_agent
```

## 2. 安装依赖并配置密码

以下以 `rag` 账号在 `/srv/my_agent` 执行。首次安装依赖实测约 18 分钟（2 核 1.7 GB 机器），使用的是阿里云 PyPI 镜像：

```bash
cd /srv/my_agent
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
umask 077
cp -n .env.example .env
chmod 600 .env
nano .env
```

在编辑器里填写长随机密码 `APP_PASSWORD`，不要留空或填 `change-me`。管理员密码 `ADMIN_PASSWORD` 使用另一个独立的随机密码；留空则关闭日志入口。保持 `ALLOW_LOCAL_DEMO=0`，服务启动时也会强制关闭本地免密模式。不要把密码写进 Git、命令行或服务文件。模型密钥按需填入，暂时不用的密钥请清空示例值。

自助注册账号默认开启（`HELIX_REGISTRATION=1`），用户可在登录页切换到「注册新账号」，注册后用用户名和密码登录；原有 `APP_PASSWORD` / `ADMIN_PASSWORD` 仍可用。账号库默认 `data/accounts.sqlite3`（自动设为仅所有者 0600，可用 `HELIX_ACCOUNTS_DB` 指定独立路径），密码只保存 scrypt 加盐哈希，连续 5 次登录失败锁定 10 分钟，管理员可在「系统日志 → 注册账号管理」停用或启用账号。若需关闭自助注册，设置 `HELIX_REGISTRATION=0`。

改完后检查配置：

```bash
.venv/bin/python -m deploy.check
```

## 3. 从仓库中的数据建库

```bash
.venv/bin/python init_db.py
.venv/bin/python scripts/load_data.py
.venv/bin/python ingest.py --no-vectors
```

本次实际输出：`trials` 220 行、`documents` 495 行（487 篇文献 + 8 份说明书）、`pipeline` 40 行、`chunks_fts` 553 块。

**向量索引**有两种情况：

- 服务器能正常调用 DashScope 时：`.venv/bin/python ingest.py --vectors`。
- 服务器调用 DashScope 报 403 `AllocationQuota.FreeTierOnly`（免费额度用尽，且控制台开着“仅使用免费额度”）时：本次处理是把另一台已用同一模型 `text-embedding-v3:1024` 为同一批数据建好的 `chroma_db/` 压缩上传，解压到 `/srv/my_agent/chroma_db/`，并核对集合内片段数为 553。也可以在阿里云百炼控制台关闭“仅使用免费额度”或充值后再在服务器上生成。

在额度恢复之前，文献提问的“问句向量化”这一步会失败，程序会自动降级为 BM25 关键词检索并在回答中如实标注；查表类问题不受影响。

## 4. 用 systemd 启动（当前演示方式）

```bash
cd /srv/my_agent
sudo install -m 644 deploy/my-agent.service /etc/systemd/system/my-agent.service
```

仓库里的 `deploy/my-agent.service` 默认让应用只监听 `127.0.0.1:8501`。本次没有域名，演示时把 `ExecStart` 改成了 `--server.address=0.0.0.0 --server.port=8501`，然后启动：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now my-agent
sudo systemctl status my-agent --no-pager
curl -fsS http://127.0.0.1:8501/_stcore/health      # 返回 ok
ss -ltn | grep ':8501'                              # 0.0.0.0:8501
```

还要在阿里云控制台的安全组添加入方向规则：自定义 TCP 8501，来源先填自己的 IP；仅为临时演示才填 `0.0.0.0/0`。规则生效后，从另一台电脑打开 `http://<ECS 公网 IP>:8501` 应看到登录页。

### 验收清单

1. 在服务器执行 `systemctl is-active my-agent` 为 `active`，健康检查返回 `ok`。启动失败时用 `sudo journalctl -u my-agent -n 40 --no-pager` 看日志。
2. 用普通密码登录，问“已获批的 siRNA 药物有哪些？”应返回 8 条，页面没有“系统日志”页签。
3. 另开无痕窗口用管理员密码登录，可以看见“系统日志”页签；公开演示时不要展示访客提问。
4. 修改密码后执行 `sudo systemctl restart my-agent`，再用新的浏览器会话验收。
5. 演示结束后：删除 8501 的安全组规则，或把来源限制为自己的 IP。升级版本前先停服备份 `system_logs.db`、`chroma_db/` 和 `.env`（`.env` 不在 Git 里）。

## 5. 正式上线：域名 + Nginx + HTTPS（可选加固）

长期对外使用时，把第 4 节改成 Nginx 反向代理，避免明文 HTTP 与直接暴露 8501：

1. 在域名服务商处解析一个域名到 ECS 公网 IP，并申请有效证书。
2. 把服务文件 `ExecStart` 改回监听 `127.0.0.1:8501`，执行 `sudo systemctl daemon-reload && sudo systemctl restart my-agent`。
3. 安装反代配置并替换示例域名与证书路径：

```bash
sudo install -m 644 deploy/my-agent.conf /etc/nginx/conf.d/my-agent.conf
sudo nano /etc/nginx/conf.d/my-agent.conf     # 把 rag.example.com 换成自己的域名，确认证书路径
sudo nginx -t && sudo systemctl reload nginx
```

4. 安全组只保留 TCP 80 和 443，删除 8501 规则。从公网打开 `https://<自己的域名>`，确认证书正常、登录前看不到问答页，再按上面的验收清单走一遍。

> 仓库里的 `deploy/my-agent.conf` 是按 Nginx 反代写的模板，本次演示未启用它（未实测域名与证书）；若采用这一节，需要按实际域名和证书路径核对。
