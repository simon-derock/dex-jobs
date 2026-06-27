#!/bin/bash
cd /media/simon/95a57c58-f902-4aed-8741-2e176150b662/dex-bot
exec venv/bin/python3 -m dex.bot.main >> /tmp/dex-bot.log 2>&1
