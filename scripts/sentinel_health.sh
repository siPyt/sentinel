echo "---UPTIME"; uptime -p; uptime
echo "---TEMP"; vcgencmd measure_temp 2>/dev/null; vcgencmd get_throttled 2>/dev/null
echo "---MEM"; free -h | head -2
echo "---DISK"; df -h / | tail -1
echo "---SERVICES"
for s in sentinel wayvnc sentinel-learn.timer eth0-stable-watch tinyproxy ssh; do printf '%-22s %s\n' "$s" "$(systemctl is-active $s 2>/dev/null)"; done
echo "---FAILED"; systemctl --failed --no-legend | head
echo "---CLOCK"; timedatectl show -p NTPSynchronized -p Timezone --value; date
echo "---COCKPIT"; curl -s -o /dev/null -w 'HTTP %{http_code} in %{time_total}s\n' --noproxy '*' http://127.0.0.1:8080/
echo "---LOGS"; ls -lt /home/admin/Desktop/AirlockLogs | head -4
echo "---LEDGER"; ls -l /var/lib/sentinel/ledger/ledger.jsonl; wc -l < /var/lib/sentinel/ledger/ledger.jsonl
echo "---SVCSTART"; systemctl show sentinel -p ActiveEnterTimestamp -p NRestarts --value
echo "---ETH"; ip -br link show eth0 eth1
