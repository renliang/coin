// pm2 配置：关键位价格监控常驻进程
// 启动:  pm2 start alerts/ecosystem.config.cjs
// 查看:  pm2 logs price-alerts   /   pm2 status
const path = require("path");
const PROJECT = path.resolve(__dirname, "..");

module.exports = {
  apps: [
    {
      name: "price-alerts",
      cwd: PROJECT,
      script: "alerts/price_alerts.py",
      interpreter: path.join(PROJECT, ".venv/bin/python"),
      args: "--watch 300", // 每 300s 检查一次
      autorestart: true,
      max_restarts: 20,
      restart_delay: 5000,
      out_file: path.join(PROJECT, "logs/pm2-price-alerts.out.log"),
      error_file: path.join(PROJECT, "logs/pm2-price-alerts.err.log"),
      time: true,
    },
  ],
};
