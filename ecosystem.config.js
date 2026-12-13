module.exports = {
  apps: [
    {
      name: "discord-bot",
      script: "main.py",
      interpreter: "/home/ubuntu/dcbot/venv/bin/python3",
      instances: 1,
      exec_mode: "fork",
      watch: false,
      env: {
        NODE_ENV: "production"
      }
    }
  ]
};

