# Guía de Despliegue Gratuito en la Nube — Geoportal INE

Arquitectura y cuentas oficiales para este despliegue (**\$0/mes**, **sin usar cuentas del despliegue anterior de `merc`**):
- **Repositorio Git**: `https://github.com/wgiron-design/geoportal_INE` (`wgiron-design`)
- **Base de Datos**: **Neon** (PostgreSQL + PostGIS, 1 GB gratis) — cuenta **`wgiron@gmail.com`**
- **Backend API + Motor WMS Nativo**: **Render Free** (Docker, 512 MB RAM, sin tarjeta; `Dockerfile` también compatible con Google Cloud Run y Hugging Face Spaces) — cuenta **`wgiron@gmail.com`**
- **Frontend + Proxy Same-Origin**: **Cloudflare Pages + Pages Functions** (gratis, 100,000 req/día) — cuenta **`wgiron@gmail.com`**

---

## Paso 1: Crear y Poblar la Base de Datos en Neon (`wgiron@gmail.com`)

1. Ingresa a [https://console.neon.tech](https://console.neon.tech) con **`wgiron@gmail.com`**.
2. Crea un proyecto nuevo:
   - **Nombre**: `geoportal-ine`
   - **Región**: **`AWS US East (Ohio)` (`us-east-2`)** o **`AWS US East (N. Virginia)` (`us-east-1`)** *(coincide con Render Ohio para mínima latencia)*.
   - **PostgreSQL**: `16` o `17`.
3. En **Dashboard → Connect**, copia las dos cadenas de conexión (de la misma rama `main`):
   - **Direct connection** *(sin `-pooler.` en el host)* → úsala desde tu PC para inicializar tablas y cargar los shapefiles.
   - **Pooled connection** *(con `-pooler.` en el host)* → úsala en Render (`DATABASE_URL`).
4. Desde PowerShell en `c:\IA\Geoportal`, ejecuta en orden (reemplazando `TU_DIRECT_DATABASE_URL`):

```powershell
$env:DATABASE_URL = "postgresql://neondb_owner:TU_PASSWORD@ep-xxxx.us-east-2.aws.neon.tech/neondb?sslmode=require"

# 1) Crear extensión PostGIS, esquemas, tablas auth y funciones de búsqueda
py scripts/init_db.py

# 2) Cargar los 10 shapefiles institucionales + índices GIN trigram + PortalConfig
py scripts/load_base_layers.py

# 3) Crear usuario administrador inicial (te pedirá la contraseña de forma segura)
py scripts/create_supervisor.py -u admin -r admin --fullname "Administrador INE"
```

> **Nota:** Limpia la variable temporal al terminar (`Remove-Item Env:DATABASE_URL`). Los ~72,500 registros de las 10 capas ocupan ~70–90 MB en Neon (menos del 10 % de tu límite gratuito de 1 GB).

---

## Paso 2: Subir Cambios a GitHub (`https://github.com/wgiron-design/geoportal_INE`)

Asegúrate de que tu repositorio **`https://github.com/wgiron-design/geoportal_INE`** tenga los nuevos archivos (`Dockerfile`, `render.yaml`, `functions/`, `deploy/pages/`, `scripts/build_pages.sh`, `scripts/load_base_layers.py`, etc.):

```powershell
git status
git add .
git commit -m "Preparar despliegue gratuito (Cloudflare Pages + Render + Neon)"
git push origin main
```

---

## Paso 3: Desplegar el Backend en Render Free (`wgiron@gmail.com`, sin tarjeta)

1. Ingresa a [https://dashboard.render.com](https://dashboard.render.com) usando exclusivamente la cuenta **`wgiron@gmail.com`** *(verifica en la esquina superior derecha no estar logueado con ninguna cuenta del proyecto anterior `merc`)*.
2. Haz clic en **New → Blueprint** y selecciona el repositorio **`wgiron-design/geoportal_INE`** (`https://github.com/wgiron-design/geoportal_INE`).
3. Render detectará automáticamente **`render.yaml`** con el servicio `geoportal-ine-api` (`plan: free`, `region: ohio`, `GEOSERVER_ENABLED=false`).
4. Cuando te pida las variables pendientes (`sync: false`), ingresa:
   - **`DATABASE_URL`**: tu cadena **Pooled** de Neon (`...pooler...neon.tech/neondb?sslmode=require`).
   - **`PUBLIC_BASE_URL`**: provisionalmente `https://geoportal-ine.pages.dev` *(o tu dominio final de Cloudflare Pages; podrás actualizarlo al terminar el Paso 4)*.
   - **`CORS_ORIGINS`**: el mismo origen de Cloudflare Pages (ej. `https://geoportal-ine.pages.dev`).
5. Espera a que termine el build Docker (~2–3 min) y verifica que `https://<tu-servicio>.onrender.com/api/health` responda HTTP `200`:
   ```json
   {"status":"ok","postgis":{"ok":true,"version":null},"geoserver":{"enabled":false,"ok":true,"mode":"postgis-native"}}
   ```

<details>
<summary>Alternativas usando el mismo Dockerfile (Google Cloud Run o Hugging Face Spaces)</summary>

- **Google Cloud Run** (cold start 2–4 s, requiere cuenta GCP):
  ```bash
  gcloud run deploy geoportal-ine-api --source . --region us-central1 --memory 512Mi --allow-unauthenticated \
    --set-env-vars "ENVIRONMENT=production,GEOSERVER_ENABLED=false,COOKIE_SECURE=true,LOG_TO_FILE=false,SESSION_PURGE_INTERVAL_SECONDS=0,DB_POOL_MIN_SIZE=0,TRUSTED_PROXIES=*" \
    --set-env-vars "DATABASE_URL=...,PUBLIC_BASE_URL=...,CORS_ORIGINS=..."
  ```
- **Hugging Face Spaces** (16 GB RAM gratis sin tarjeta): crea un Space SDK **Docker**, sube el repo (puerto `7860` vía variable `PORT=7860`) y define las mismas variables en *Settings → Variables and secrets*.

</details>

---

## Paso 4: Desplegar el Frontend en Cloudflare Pages (`wgiron@gmail.com`)

1. Ingresa a [https://dash.cloudflare.com](https://dash.cloudflare.com) con **`wgiron@gmail.com`**.
2. Ve a **Workers & Pages → Create → Pages → Connect to Git** y conecta **`wgiron-design/geoportal_INE`**.
3. Configura el build exactamente así:
   - **Production branch**: `main`
   - **Build command**: `bash scripts/build_pages.sh`
   - **Build output directory**: `dist_pages`
4. Antes o después del primer deploy, ve a **Settings → Environment variables** (Production y Preview) y agrega:
   - **`BACKEND_URL`** = `https://<tu-servicio>.onrender.com` *(sin barra `/` al final)*.
5. Haz un **Retry deployment** (para que Cloudflare Pages tome `BACKEND_URL` en las Pages Functions).
6. Si la URL asignada por Cloudflare Pages fue distinta a `https://geoportal-ine.pages.dev` (por ejemplo `https://geoportal-ine-xyz.pages.dev`), actualiza `PUBLIC_BASE_URL` y `CORS_ORIGINS` en Render con la URL exacta de Pages.

---

## Paso 5: Verificación en Producción

1. **Visor público** (`https://<tu-proyecto>.pages.dev/`):
   - Verifica que carguen las capas WMS (`departamentos`, `lagos`, `rios`), el buscador sin tildes (`Petén` → `peten`), clic de identificación en el mapa y descarga CSV/GeoJSON/SHP.
2. **Salud del sistema** (`https://<tu-proyecto>.pages.dev/api/health`):
   - Debe responder HTTP `200` a través del proxy de Cloudflare Pages Functions.
3. **Modo Supervisor** (`https://<tu-proyecto>.pages.dev/admin/login`):
   - Inicia sesión con el usuario creado en el Paso 1, comprueba que redirige a `/admin/`, edita un estilo o guarda configuración y verifica que las cookies `HttpOnly` funcionan en el mismo origen.

> [!NOTE]
> **Consideraciones de la capa gratuita:**
> - **Render Free** suspende el contenedor tras **15 minutos** sin peticiones; la primera visita después de inactividad tardará ~30–50 s en despertar.
> - **Neon Free** ofrece **100 CU-horas/mes** y escala a cero a los 5 min sin consultas. Con `DB_POOL_MIN_SIZE=0` y `SESSION_PURGE_INTERVAL_SECONDS=0` (ya configurados en `render.yaml`), Neon no se despierta cuando no hay usuarios conectados.
