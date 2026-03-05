# xreader / x-digest 安装说明

本包仅包含技能代码，不包含任何密钥、chat id、登录态。

## 1) 解压到 OpenClaw 运行目录

```bash
mkdir -p ~/.openclaw/skills/xreader
cp -r /path/to/xreader-safe-package/* ~/.openclaw/skills/xreader/
chmod +x ~/.openclaw/skills/xreader/scripts/*.py
```

## 2) 首次登录 X（必须）

```bash
python3 ~/.openclaw/skills/xreader/scripts/xreader.py open-login
```

在打开的浏览器会话中完成登录（含 2FA）。

## 3) 先做单命令验证

```bash
python3 ~/.openclaw/skills/xreader/scripts/xreader.py profile OpenAI --limit 3
```

若看到 `LOGIN_REQUIRED`，说明登录未完成。

## 4) 配置分组文件

```bash
mkdir -p ~/.openclaw/x-digest
cat > ~/.openclaw/x-digest/groups.txt <<'GROUPS'
# One group per line (comma-separated handles, no @).
# Keep 3-6 handles per group.
tech_news_en,ai_research_lab,product_updates
china_ai_news,china_tech_media,startup_watch
open_source_ai,ml_engineering,infra_updates
GROUPS
```

也可以直接从仓库示例复制：

```bash
cp /path/to/x-digest/groups.example.txt ~/.openclaw/x-digest/groups.txt
```

## 5) 单批次试跑（推荐）

```bash
head -n 1 ~/.openclaw/x-digest/groups.txt > /tmp/x-one-group.txt
python3 ~/.openclaw/skills/xreader/scripts/x_daily_digest_runner.py \
  --chat chat:YOUR_FEISHU_CHAT_ID \
  --tz Asia/Shanghai \
  --groups-file /tmp/x-one-group.txt \
  --pause-seconds 0 \
  --max-scrolls 12 \
  --max-tweets-per-handle 60 \
  --max-items-per-handle 8 \
  --gateway-wait-seconds 120 \
  --translate \
  --translate-agent orch \
  --translate-timeout-seconds 240
```

## 6) systemd 定时（可选）

创建：`~/.config/systemd/user/openclaw-x-digest.service`

```ini
[Unit]
Description=OpenClaw X Daily Digest
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
Environment=TZ=Asia/Shanghai
Environment=PATH=%h/.local/bin:%h/.nvm/current/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/python3 %h/.openclaw/skills/xreader/scripts/x_daily_digest_runner.py \
  --chat chat:YOUR_FEISHU_CHAT_ID \
  --tz Asia/Shanghai \
  --groups-file %h/.openclaw/x-digest/groups.txt \
  --pause-seconds 90 \
  --max-scrolls 12 \
  --max-tweets-per-handle 60 \
  --max-items-per-handle 8 \
  --gateway-wait-seconds 120 \
  --translate \
  --translate-agent orch \
  --translate-timeout-seconds 240
```

创建：`~/.config/systemd/user/openclaw-x-digest.timer`

```ini
[Unit]
Description=OpenClaw X Daily Digest Timer

[Timer]
OnCalendar=*-*-* 08:30:00 Asia/Shanghai
Persistent=true

[Install]
WantedBy=timers.target
```

启用：

```bash
systemctl --user daemon-reload
systemctl --user enable --now openclaw-x-digest.timer
systemctl --user status openclaw-x-digest.timer --no-pager
```

## 7) 日志排错

```bash
journalctl --user -u openclaw-x-digest.service -n 200 --no-pager
```
