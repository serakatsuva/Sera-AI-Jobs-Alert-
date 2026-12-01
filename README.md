# Sera AI Jobs Alert | Data & Information Management and Systems

Bot Telegram (@SeraIAJobsAlertIMs_bot) qui cherche automatiquement les offres en
**Information Management, Data, GIS, M&E, BI et IA**, met en avant la **RDC, l'Afrique
et l'humanitaire**, et publie une page web filtrable.

Tourne gratuitement sur **GitHub Actions** (toutes les 4 heures (6 fois par jour)

## Sources
| Source | Type | Note |
|---|---|---|
| ReliefWeb (OCHA) | API | Nécessite un *appname* gratuit (voir étape 4) |
| UNjobs — RDC | RSS | Ajoute d'autres flux dans `config.json` → `rss_feeds` |
| Remotive, Jobicy, Arbeitnow | API | Postes data/IA en télétravail |

## Installation (10 minutes)

1. **Régénère ton token** : dans @BotFather → `/revoke` → choisis ton bot. Garde le nouveau token.
2. Ouvre ton bot dans Telegram et envoie-lui **/start** (sinon il ne peut pas t'écrire).
3. Crée un dépôt GitHub (ex. `Sera-AI-Jobs-Alert-`) et dépose tous ces fichiers.
4. Dépôt → **Settings → Secrets and variables → Actions → New repository secret** :
   - `TELEGRAM_BOT_TOKEN` = le nouveau token
   - `TELEGRAM_CHAT_ID` = *(optionnel)* ton ID ; sinon il est détecté tout seul après ton /start
   - `RELIEFWEB_APPNAME` = *(optionnel mais recommandé)* demande-le sur
     https://apidoc.reliefweb.int/parameters#appname
5. **Settings → Pages** → Source : *Deploy from a branch* → `main` / dossier `/docs`.
6. Onglet **Actions** → *Sera Jobs Alert* → **Run workflow**.

Au premier lancement tu reçois un message de bienvenue puis les 15 offres les plus
pertinentes ; ensuite seulement les **nouvelles**.

## Bot public : commandes
Toute personne qui envoie **/start** au bot est abonnée. Commandes disponibles :
`/latest` · `/closing` · `/drc` · `/search GIS Goma` · `/filter GIS, P-3` (`/filter off`) · `/web` · `/stop` · `/help`

- Les nouvelles offres sont vérifiées **toutes les 4 heures** (`jobs.yml`).
- Les commandes reçoivent une réponse **dans les 15 minutes** (`commands.yml`).
- Un utilisateur qui bloque le bot est retiré automatiquement.

### Canal Telegram (optionnel, conseillé pour beaucoup d'abonnés)
1. Crée un canal public, par exemple `@SeraAIJobs`.
2. Ajoute le bot comme **administrateur** du canal.
3. Ajoute le secret `TELEGRAM_CHANNEL` = `@SeraAIJobs`.

## Personnaliser
Tout se règle dans `config.json` : mots-clés, exclusions, mots prioritaires,
nombre max d'alertes par passage, flux RSS supplémentaires.
