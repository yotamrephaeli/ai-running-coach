# העלאת YouRun לשרת

המדריך מתאים לכל שרת Linux וירטואלי (VPS) עם Ubuntu 24.04, אצל כל ספק. מספיקים 2GB זיכרון ו־20GB דיסק.

על השרת ירוצו חמישה רכיבים: האפליקציה, ה־worker שמסנכרן מ־Garmin, Postgres, Redis ו־Caddy. Caddy הוא היחיד שפתוח לאינטרנט, והוא מנפיק ומחדש לבד את תעודת ה־HTTPS.

> כלל ברזל: את קובץ `.env` בשרת כותבים רק אתם. אף פעם לא מדביקים מפתחות בצ'אט.

## 1. מה צריך לפני שמתחילים

- שרת VPS עם Ubuntu 24.04 וגישת SSH עם מפתח (לא סיסמה).
- דומיין, למשל `coach.example.com`.
- אצל ספק הדומיין: רשומת `A` שמפנה את הדומיין לכתובת ה־IP של השרת. ייתכן שיעברו כמה דקות עד שהרשומה תתעדכן.

## 2. הכנת השרת

מתחברים לשרת ב־SSH ומריצים:

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y ca-certificates curl git ufw
```

חומת אש, רק SSH ואתר:

```bash
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443
sudo ufw enable
```

התקנת Docker לפי ההוראות הרשמיות: https://docs.docker.com/engine/install/ubuntu/

אחרי ההתקנה:

```bash
sudo usermod -aG docker $USER
```

מתנתקים ומתחברים שוב כדי שההרשאה תיכנס לתוקף.

## 3. הורדת הקוד

הריפו פרטי, ולכן יוצרים לשרת "Deploy key" לקריאה בלבד:

```bash
ssh-keygen -t ed25519 -f ~/.ssh/yourun_deploy -N ""
cat ~/.ssh/yourun_deploy.pub
```

ב־GitHub: הריפו → Settings → Deploy keys → Add deploy key. מדביקים את המפתח **הציבורי** (`.pub`) ולא מסמנים הרשאת כתיבה.

```bash
sudo mkdir -p /opt/ai-running-coach && sudo chown $USER /opt/ai-running-coach
GIT_SSH_COMMAND="ssh -i ~/.ssh/yourun_deploy" git clone git@github.com:yotamrephaeli/ai-running-coach.git /opt/ai-running-coach
cd /opt/ai-running-coach
git config core.sshCommand "ssh -i ~/.ssh/yourun_deploy"
```

## 4. קובץ ההגדרות `.env`

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

מה משנים לעומת המחשב המקומי:

| משתנה | ערך בשרת |
|---|---|
| `APP_ENV` | `prod` |
| `DOMAIN` | הדומיין, למשל `coach.example.com` |
| `PUBLIC_BASE_URL` | `https://` ואחריו הדומיין |
| `COOKIE_SECURE` | `true` |
| `POSTGRES_PASSWORD` | סיסמה חדשה וארוכה |
| `DATABASE_URL` | עם הסיסמה החדשה, והמארח `postgres` |
| `OAUTH_STATE_SECRET` | ערך אקראי חדש |
| `PRIVACY_CONTACT_EMAIL` | כתובת לפניות פרטיות, אם רוצים שתופיע בדף הפרטיות |

ערך אקראי חזק מייצרים כך:

```bash
openssl rand -base64 32
```

לגבי `ENCRYPTION_KEYS`:
- אם מעבירים לשרת את הנתונים מהמחשב (סעיף 8), משתמשים **באותו** מפתח, אחרת אי אפשר לפענח את החיבור ל־Garmin.
- אם מתחילים נקי, מייצרים מפתח חדש:

```bash
docker run --rm python:3.12-slim sh -c "pip -q install cryptography && python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'"
```

השרת מסרב לעלות עם `APP_ENV=prod` אם `COOKIE_SECURE` לא `true` או אם `PUBLIC_BASE_URL` לא מתחיל ב־`https://`. זה מכוון.

## 5. הפעלה

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec app alembic upgrade head
```

בדיקה: פותחים את `https://` והדומיין בדפדפן. בפעם הראשונה Caddy מנפיק תעודה, וזה יכול לקחת עד דקה.

## 6. Google

ב־Google Cloud Console, בפרויקט `ai-running-coach`:

1. APIs & Services → Credentials → ה־OAuth client → Authorized redirect URIs: מוסיפים `https://` ואחריו הדומיין ו־`/auth/google/callback`.
2. OAuth consent screen: כל עוד הוא במצב Testing, רק משתמשים שמופיעים ב־Test users יכולים להתחבר. מוסיפים שם כל מי שמזמינים, או מפרסמים את המסך (Publish app).

## 7. גיבוי לילי

```bash
chmod +x scripts/backup.sh
crontab -e
```

מוסיפים את השורה:

```
15 3 * * * cd /opt/ai-running-coach && ./scripts/backup.sh >> backups/backup.log 2>&1
```

הגיבויים נשמרים ב־`backups/`, ונשארים 14 הלילות האחרונים. הם מכילים מידע אישי, לכן הם נגישים רק למשתמש שלכם. כדאי להעתיק אותם מדי פעם גם מחוץ לשרת.

שחזור מסד הנתונים מגיבוי:

```bash
gunzip -c backups/db-YYYY-MM-DD_HHMM.sql.gz | docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres psql -U coach coach
```

## 8. העברת הנתונים מהמחשב (לא חובה)

במחשב, מתוך תיקיית הפרויקט:

```bash
docker compose exec -T postgres pg_dump -U coach --clean --if-exists coach > coach.sql
scp coach.sql השרת:/opt/ai-running-coach/
```

בשרת:

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec -T postgres psql -U coach coach < coach.sql
rm coach.sql
```

אחר כך מוחקים גם את `coach.sql` מהמחשב. קובצי ה־FIT יורדו מחדש מ־Garmin בסנכרון הבא.

## 9. עדכון גרסה

אחרי שמיזגתם PR:

```bash
cd /opt/ai-running-coach
git pull
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.prod.yml exec app alembic upgrade head
```

## 10. pgAdmin לשרת

מסד הנתונים לא פתוח לאינטרנט. מתחברים דרך מנהרת SSH מהמחשב:

```bash
ssh -N -L 5434:127.0.0.1:5433 השרת
```

ב־pgAdmin: Host `localhost`, Port `5434`, משתמש ומסד `coach`, והסיסמה מ־`.env` של השרת.

## 11. יומנים

```bash
docker compose -f docker-compose.yml -f docker-compose.prod.yml logs -f app worker
```

בשרת היומנים נכתבים כשורות JSON. אין בהם תוכן שיחות, נתוני בריאות או סיסמאות.
