#!/usr/bin/env sh
# Nightly backup on the server: the database and the stored FIT files.
# Keeps the last 14 of each. Run from the repository folder, e.g. by cron:
#   15 3 * * * cd /opt/ai-running-coach && ./scripts/backup.sh >> backups/backup.log 2>&1
set -eu

COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
STAMP=$(date +%Y-%m-%d_%H%M)
mkdir -p backups
umask 077  # backups hold personal data: owner-only

$COMPOSE exec -T postgres pg_dump -U coach --clean --if-exists coach | gzip > "backups/db-$STAMP.sql.gz"
$COMPOSE exec -T app tar -czf - -C /app data > "backups/fit-$STAMP.tar.gz"

ls -1t backups/db-*.sql.gz | tail -n +15 | xargs -r rm --
ls -1t backups/fit-*.tar.gz | tail -n +15 | xargs -r rm --
echo "backup $STAMP done"
