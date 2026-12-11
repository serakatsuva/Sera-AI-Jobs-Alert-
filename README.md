# Sera AI Jobs Alert | Data & Information Management and Systems

Bot Telegram (@SeraIAJobsAlertIMs_bot) qui cherche automatiquement les offres en
**Information Management, Data, GIS, M&E, BI et IA**, met en avant la **RDC, l'Afrique
et l'humanitaire**, et publie une page web filtrable.

Tourne gratuitement sur **GitHub Actions** (toutes les heures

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
Toute personne qui envoie **/start** au bot est abonnée, choisit ses domaines, sa région et sa langue.

| Commande | Rôle |
|---|---|
| `/latest` · `/closing` · `/drc` | Dernières offres · clôture sous 3 jours · RDC/Afrique/humanitaire |
| `/search GIS Goma` | Recherche par mots-clés |
| `/topics` · `/region` · `/lang` | Domaines (boutons) · RDC / Afrique / monde · Français / English |
| `/saved` | Offres sauvées avec ⭐ (rappel personnel 1–2 jours avant la clôture) |
| `/news` | 📚 Articles clés (Data, IM, ICT, SIG, S&E, IA, carrière) : chaque jour / chaque semaine / désactivé |
| `/feedback texte` | Envoie une idée ou un problème au propriétaire |
| `/stop` · `/help` | Désabonnement (avec la raison, en un clic) · aide |
| `/postjob Titre \| Organisation \| Lieu \| JJ/MM/AAAA \| Lien \| Grade` | **Propriétaire** : publier une offre trouvée ailleurs (LinkedIn, WhatsApp…) |
| `/stats` · `/subscribers` · `/announce texte` · `/poll Question \| A \| B` | **Réservé au propriétaire** : statistiques · noms · message à tous · sondage (résultats cumulés) |

- Nouvelles offres : **toutes les heures** (`jobs.yml`) · commandes : **toutes les 15 minutes** (`commands.yml`).
- Résumé hebdomadaire chaque **lundi**.
- La liste des abonnés est **chiffrée** (`data/store.enc`) avec le token du bot : si tu changes le token,
  ajoute d'abord l'ancien en secret `STORE_KEY`, sinon la liste devient illisible.
- Sources : ReliefWeb, UN Careers, HCR (UNHCR), PAM (WFP), Remotive et Jobicy (télétravail ouvert à l'Afrique uniquement).

### Canal Telegram (optionnel, conseillé pour beaucoup d'abonnés)
1. Crée un canal public, par exemple `@SeraAIJobs`.
2. Ajoute le bot comme **administrateur** du canal.
3. Ajoute le secret `TELEGRAM_CHANNEL` = `@SeraAIJobs`.

## Personnaliser
Tout se règle dans `config.json` : mots-clés, exclusions, mots prioritaires,
nombre max d'alertes par passage, flux RSS supplémentaires.
