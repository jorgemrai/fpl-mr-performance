# Mr FPL Performance

Compara jugadores de la Fantasy Premier League con radares de percentiles por posición.
Páginas: tabla de jugadores, `/compare` (radar de 2-4 jugadores) y `/captain` (capitán sugerido:
rival + forma + titularidad, pesos arbitrarios en `config/captain.yml`; no garantiza resultado).

App 100% estática (Next.js `output: 'export'`) hosteada en GitHub Pages. Sin backend.

```
GitHub Actions (cron) → Python (ingest + métricas) → JSON estáticos → Next.js → GitHub Pages
```

## Uso local

```bash
make install          # uv sync + npm ci
make ingest export    # baja datos de la FPL y genera web/public/data/*.json
make dev              # http://localhost:3000
make test             # pytest (sin red, con fixtures en tests/fixtures/)
```

Flags de ingesta: `make ingest FORCE=1` (sobrescribe el snapshot de la GW) y
`make ingest HISTORY=1` (descarga además `element-summary` de cada jugador).

## Despliegue (GitHub Pages)

1. *Settings → Pages → Source: **GitHub Actions***.
2. Deploy key con escritura: genera un par SSH, la pública en *Settings → Deploy keys* (**Allow write
   access**) y la privada como secret `DEPLOY_KEY`. El ruleset de `main` deja pasar el push del bot por
   esa vía (bypass "Deploy keys").
3. Lanza **Update FPL data** (`update.yml`) a mano la primera vez. Hace ingest + export y commitea
   `data/snapshots/` y `web/public/data/` con la deploy key; ese push dispara **Deploy to GitHub Pages**
   (`deploy.yml`), que se ejecuta en cada push a `main`.
4. A partir de ahí corre a diario (06:17 UTC; GitHub puede retrasarlo unas horas).

Solo se publica `web/out` (HTML + JSON). Los snapshots Parquet se quedan en el repo.
El `basePath` se calcula a partir del nombre del repo (`/<repo>`).

## Brain: email con tus decisiones antes de cada deadline

El workflow **Brain** (`.github/workflows/brain.yml`) se ejecuta cada hora. Cuando faltan ~24 h y ~3 h para
el deadline, envía **un** email (sin duplicados) con:
- el fichaje recomendado o "guardar";
- capitán y vice;
- los chips que te quedan;
- tu XI en cancha con la banca y el xP total;
- alertas, 3 diferenciales y el marcador del capitán.

Usa las métricas xp, xp5_m y Ventaja; los umbrales están en `config/brain.yml`.

### Configurar los secrets
En GitHub: *Settings → Secrets and variables → Actions → New repository secret*. Nunca los pongas en el código.

| Secret | Qué es |
|---|---|
| `FPL_ENTRY_ID` | El número de tu equipo: aparece en la URL de "Points", `fantasy.premierleague.com/entry/<ID>/event/<GW>` |
| `SMTP_HOST` | Servidor de correo saliente, p. ej. `smtp.gmail.com` |
| `SMTP_PORT` | `587` (STARTTLS) o `465` (SSL) |
| `SMTP_USER` | Usuario SMTP; también es el remitente |
| `SMTP_PASSWORD` | Contraseña SMTP. En Gmail, una **contraseña de aplicación**, no tu contraseña normal |
| `MAIL_TO` | Dirección que recibe el email |
| `FPL_FREE_TRANSFERS` *(opcional)* | Fija a mano tus transfers libres si el cálculo no coincide |

Sin los secrets, el workflow termina en verde y avisa de cuáles faltan.

### Probar sin enviar
*Actions → Brain → Run workflow → mode: `test`* genera el email con un **equipo ficticio** y lo deja como
artifact (`brain-test-html`). En local: `make brain-test` (genera `brain_test.html`; no lo commitees, está en `.gitignore`).

### Límites (la API pública no da más sin login)
- **Tu equipo:** es el del último deadline. Los fichajes que ya hayas hecho para la próxima GW no se ven hasta su deadline.
- **Precios de venta:** se calculan (compra + mitad de la subida).
- **Transfers libres:** se calculan con tu historial. Si no coinciden, fíjalos con `FPL_FREE_TRANSFERS`.
- **Porteros:** xP simplificado (aparición + portería a cero).
- **Privacidad:** nada personal en el repo ni en los logs. El equipo, el ID y el correo solo viven en los secrets.

¿Quieres aportar? Lee [CONTRIBUTING.md](CONTRIBUTING.md).

Más detalle de convenciones y arquitectura en [CLAUDE.md](CLAUDE.md). Siguientes fases en [BACKLOG.md](BACKLOG.md).

---

Proyecto no oficial, sin afiliación con la Premier League ni con Fantasy Premier League.
