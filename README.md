# Hyperliquid 巨鲸监控

实时监控 Hyperliquid 交易所上指定地址的持仓变化，通过 Telegram 发送通知。

## 功能特性

- 📊 **持仓快照**：当任何币种的 szi（持仓数量）发生变化时，自动发送持仓快照
- 📉 **减仓提醒**：检测到大幅减仓时发送提醒（阈值可配置）
- 🧯 **清仓提醒**：检测到完全清仓时发送提醒
- 🔁 **反手提醒**：检测到持仓方向反转时发送提醒
- ⏰ **定时检查**：每 10 分钟检查一次持仓变化（仅在 szi 变化时发送）

## 安装依赖

```bash
pip install requests websocket-client
```

## 配置说明

1. **复制配置文件**：
   ```bash
   cp config_example.py config_local.py
   ```

2. **编辑 `config_local.py`**，填入你的真实配置：
   - `HL_USER`: 要监控的 Hyperliquid 钱包地址
   - `TG_BOT_TOKEN`: Telegram Bot Token（从 @BotFather 获取）
   - `TG_CHAT_ID`: Telegram Chat ID（用于接收通知的聊天ID）

## 运行

```bash
python 监控.py
```

## 参数说明

可在 `监控.py` 中调整以下参数：

- `SUMMARY_EVERY_SEC`: 定时检查间隔（秒），默认 600 秒（10分钟）
- `ALERT_COOLDOWN_SEC`: 减仓/清仓/反手提醒的冷却时间（秒），默认 20 秒
- `SNAPSHOT_COOLDOWN_SEC`: 快照发送的冷却时间（秒），默认 15 秒
- `MIN_NOTIONAL_TO_WATCH`: 最小持仓名义价值（USD），低于此值不显示，默认 20000
- `REDUCE_USD_THRESHOLD`: 减仓提醒的 USD 阈值，默认 10000
- `REDUCE_PCT_THRESHOLD`: 减仓提醒的比例阈值，默认 0.12（12%）

## 注意事项

- ⚠️ **不要将 `config_local.py` 上传到 GitHub**，该文件包含敏感信息
- 脚本会自动创建 `hl_state_cache.json` 文件用于保存状态，该文件也不会被上传
- 确保你的 Telegram Bot 有发送消息的权限

## 许可证

MIT License
