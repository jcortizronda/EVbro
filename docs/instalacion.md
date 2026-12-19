# Instalar EVbro paso a paso (sin saber de Docker)

*English version: [docs/en/install.md](en/install.md).*

Esta guía es para quien quiere tener **EVbro, el compañero de tu coche**, en su casa y no ha montado nunca un servidor. No hace falta tocar el código ni compilar nada: EVbro se distribuye como una **imagen** lista para usar y se arranca con dos ficheros. Si algo no sale como se describe, copia el mensaje de error tal cual y pregunta en el repositorio ([github.com/jcortizronda/EVbro](https://github.com/jcortizronda/EVbro)).

Tiempo estimado: 20 minutos la primera vez.

## 1. Qué hace falta

- **Un ordenador que esté siempre encendido** en casa: un mini PC, una Raspberry Pi 4 o 5 (64 bits), un NAS con Docker o una máquina virtual. Con 1 GB de RAM y 2 GB de disco libres sobra. EVbro consume unos 300 MB de memoria.
- Una **Raspberry Pi 3B** (1 GB) vale para uno o dos coches, solo con el sistema de 64 bits, mejor con un disco SSD por USB en vez de la tarjeta SD y con algo de *swap*; va más lenta que una Pi 4 o 5.
- **Linux de 64 bits** en ese ordenador (Debian, Ubuntu, Raspberry Pi OS (64-bit)…). En una Raspberry Pi, `dpkg --print-architecture` tiene que decir `arm64`: si dice `armhf`, el sistema es el de 32 bits (aunque `uname -m` diga `aarch64`) y EVbro no arranca en él; graba el de 64 bits con *Raspberry Pi Imager*. También funciona en Windows o Mac con *Docker Desktop*, pero esta guía supone Linux porque es lo normal en un servidor de casa.
- **Tu cuenta de la app oficial de Ebro** (teléfono, contraseña y PIN de control remoto). EVbro habla con el coche a través de esa cuenta.
- Opcional pero recomendable: un **dominio** apuntando a tu casa y HTTPS (apartado 7). Sin HTTPS todo funciona dentro de tu red; las notificaciones en el móvil y el acceso con huella exigen HTTPS.

EVbro son **dos programas** que arrancan juntos: la aplicación y su base de datos (PostgreSQL). Los dos vienen preparados en el fichero `docker-compose.yml`; no tienes que instalar la base de datos aparte ni configurarla. Los datos se guardan en dos «volúmenes» de Docker (la base de datos y los ficheros: facturas, fotos, claves) que sobreviven a reinicios y actualizaciones.

## 2. Instalar Docker

En el servidor, abre una terminal (o entra por SSH) y ejecuta, línea a línea:

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```

Cierra la sesión y vuelve a entrar para que el segundo comando tenga efecto. Comprueba que funciona:

```bash
docker compose version
```

Debe responder algo como `Docker Compose version v2.x`. Si dice «command not found», Docker no se instaló bien: vuelve a ejecutar el primer comando y lee lo que diga.

### La forma rápida: un solo guion

Con Docker funcionando, el guion `instalar.sh` hace por ti los apartados 3, 4 y 5 y los pasos 1 y 2 del 6:

```bash
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/instalar.sh
bash instalar.sh
```

Te hace cuatro preguntas: quién tiene el servidor y un correo de contacto (salen en el aviso legal de tu servidor), la zona horaria (Intro deja la que sale entre corchetes) y si quieres abrir la consola de administración desde otro equipo de tu casa (lo normal si el servidor no tiene pantalla). Genera las dos claves, lo deja todo en `~/evbro`, arranca EVbro y te ofrece hacer una copia de seguridad cada noche. Al terminar te dice la dirección de la consola, el **código de configuración** y la dirección de la app, y te enseña la clave de cifrado `ENCRYPTION_KEY`: **guárdala fuera del servidor** (en tu gestor de contraseñas). Sigue en el apartado 6 desde el paso 3.

Si se para, te dice por qué y qué hacer; cuando lo arregles, vuelve a ejecutar `bash instalar.sh` y seguirá donde lo dejó. No toca nunca una instalación que ya funciona: para eso está `actualizar.sh` (apartado 11). Si prefieres hacerlo a mano, sigue con el apartado 3.

## 3. Descargar los dos ficheros de EVbro

```bash
mkdir -p ~/evbro && cd ~/evbro
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/docker-compose.yml
curl -fsSL  https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/.env.example -o .env
```

Ahora tienes en `~/evbro` el fichero `docker-compose.yml` (no hay que tocarlo) y `.env` (la configuración, que sí vas a editar).

## 4. Configurar `.env` (lo mínimo)

Abre el fichero con un editor sencillo:

```bash
nano .env
```

Cambia **solo estas líneas**; el resto déjalo como está:

| Línea | Qué poner | Por qué |
| :--- | :--- | :--- |
| `POSTGRES_PASSWORD=` | El resultado de ejecutar `openssl rand -hex 24` (ejecútalo antes de abrir `nano` y copia lo que devuelve; solo letras y números: símbolos como `#`, `@` o `/` impiden arrancar). **No la cambies después**: la base de datos la fija la primera vez que arranca | Es la contraseña interna de la base de datos; no la vas a teclear nunca |
| `ENCRYPTION_KEY=` | El resultado de ejecutar `openssl rand -base64 32` (igual: antes de abrir `nano`) | Con esta clave se cifran tu contraseña y tu PIN de Ebro. **Guárdala también fuera del servidor** (gestor de contraseñas): si la pierdes, habrá que volver a conectar la cuenta de Ebro, y los documentos, facturas y fotos que hayas subido ya no se podrán abrir |
| `TIMEZONE=` | `Europe/Madrid` (o la tuya) | Para que la carga programada y las horas salgan bien |
| `LEGAL_OPERATOR=` | Tu nombre o «Casa de Juan» | Sale en el aviso legal de tu servidor |
| `LEGAL_CONTACT=` | Tu correo | Idem |

Cada valor va **pegado detrás del `=`, en la misma línea**, sin comillas y sin saltos de línea. Así quedan las tres últimas una vez rellenas, con tus datos (las dos claves van igual: lo que devolvió cada orden, pegado detrás de su `=`):

```
TIMEZONE=Europe/Madrid
LEGAL_OPERATOR=Casa de Juan
LEGAL_CONTACT=juan@example.com
```

Guarda con `Ctrl+O`, Intro, y sal con `Ctrl+X`. Después ejecuta `chmod 600 .env`: el fichero lleva la clave de cifrado y la contraseña de la base de datos, y así solo lo puede leer tu usuario.

Un aviso:
- `WEB_PORT=8080` es el puerto por el que se abrirá EVbro. Si el 8080 ya lo usa otra cosa en ese ordenador, cambia el número (por ejemplo `8081`).

## 5. Arrancar

```bash
docker compose pull
docker compose up -d
```

La primera vez descarga unos cientos de MB (la aplicación y PostgreSQL). Con estos dos ficheros no se compila nada: la aplicación se descarga hecha, y las órdenes con `--build` que veas en otros documentos son para quien tiene el código completo, no para ti. Cuando termine, comprueba que los dos contenedores están en marcha:

```bash
docker compose ps
```

Tienen que aparecer `evbro` y `evbro-db`, y en la columna `STATUS` de los dos algo como `Up 20 seconds (healthy)` (los primeros segundos dice `health: starting`). Si `evbro` se reinicia una y otra vez (`Restarting`), mira el motivo con `docker compose logs --tail 50 app`.

El puerto de la aplicación queda abierto a **toda la red** a la que esté conectado el ordenador (`0.0.0.0`): en casa, cualquier equipo de tu red; en un servidor alquilado, internet entero y sin HTTPS. Para limitarlo, pon en `.env` `BIND_ADDRESS=127.0.0.1` (solo el propio servidor, lo que pide el apartado 7) o `BIND_ADDRESS=` con la IP del servidor en tu red, y vuelve a hacer `docker compose up -d`.

## 6. Primer arranque: el administrador y tu usuario

EVbro tiene **dos puertas**:

- **La aplicación** (puerto `WEB_PORT`, 8080 por defecto): la que usas tú y quien comparta tus coches. Es la que se publica en internet.
- **La consola de administración** (puerto 8082, solo dentro de tu red local): desde ahí se crean las cuentas y se ajusta el servidor. Nunca se publica en internet.

Pasos:

1. **Si el servidor no tiene pantalla**, prepara antes la consola para abrirla desde otro equipo: quita en `.env` el `#` de la línea `ADMIN_BIND_ADDRESS` y pon la IP del servidor en tu red (la primera que devuelve `hostname -I`; por ejemplo `ADMIN_BIND_ADDRESS=192.168.1.50`), y haz `docker compose up -d` otra vez. Si vas a usar el navegador del propio servidor, sáltate este paso.
2. Saca el **código de configuración** del registro:
   ```bash
   docker compose logs app | grep "código de configuración"
   ```
   Cambia cada vez que EVbro arranca: si lo reinicias antes de crear el administrador, vuelve a sacarlo. Si no sale nada, espera medio minuto y repite.
3. Abre la consola: desde el propio servidor, `http://localhost:8082`; desde otro equipo, `http://IP-DEL-SERVIDOR:8082`.
4. Crea el administrador con el código, un nombre y una contraseña de al menos 10 caracteres. El administrador **no tiene coches**: solo gestiona el servidor. En el mismo formulario hay dos preguntas, que puedes cambiar más tarde: si usas el **catálogo de consumibles del proyecto** (en línea, recomendado) o solo el de tu servidor, y si quieres enviar **informes anónimos** para ayudar a mejorar EVbro.
5. En la pestaña **Gestores**, pulsa **Crear gestor**: ese será **tu usuario de verdad**, el que tiene los coches. Apunta el usuario y la contraseña.
6. Abre la aplicación: `http://IP-DEL-SERVIDOR:8080` (o el puerto que pusiste en `WEB_PORT`) y entra con el gestor.
7. Ve a **Más → Ajustes y cuenta → Cuenta → Conectar** e introduce el teléfono, la contraseña y el PIN de la app oficial de Ebro. En unos segundos aparecen tus coches y EVbro empieza a recoger datos.

Ya está funcionando. El resto de esta guía es para sacarle todo el partido.

## 7. HTTPS y acceso desde fuera de casa (recomendado)

Sin HTTPS, EVbro solo es cómodo dentro de casa, y el móvil no puede recibir avisos ni usar la huella. La forma más sencilla es poner **Caddy** delante, que consigue y renueva los certificados solo. Necesitas un dominio (vale uno gratuito de DuckDNS) apuntando a la IP pública de tu casa y abrir en el router los puertos 80 y 443 hacia el servidor.

1. Instala Caddy en el mismo servidor: [caddyserver.com/docs/install](https://caddyserver.com/docs/install).
2. Edita `/etc/caddy/Caddyfile` y deja solo esto (con tu dominio; si cambiaste `WEB_PORT`, pon ese puerto en vez de `8080`):
   ```caddyfile
   micoche.duckdns.org {
       request_body {
           max_size 20MB
       }
       reverse_proxy 127.0.0.1:8080 {
           header_up Host {host}
           header_up X-Real-IP {remote_host}
       }
   }
   ```
3. En el `.env` de EVbro quita el `#` de las tres líneas del bloque «Behind an HTTPS reverse proxy» (`COOKIE_SECURE=true`, `BIND_ADDRESS=127.0.0.1` para que el puerto 8080 solo lo vea Caddy, y `FORWARDED_ALLOW_IPS=172.16.0.0/12`) y reinicia: `docker compose up -d`.
4. Reinicia Caddy (`sudo systemctl reload caddy`) y abre `https://micoche.duckdns.org`.

**No publiques nunca el puerto 8082** (la consola de administración) en el router ni en Caddy.

## 8. Instalar EVbro en el móvil

Abre la dirección de EVbro en Chrome (Android) o Safari (iPhone) y usa **«Añadir a la pantalla de inicio»** (Chrome lo ofrece solo; en iPhone está en el botón Compartir). Se abre a pantalla completa, como una app, y funciona sin conexión con los últimos datos.

Para los avisos: **Más → Ajustes y cuenta → Avisos → Activar en este dispositivo** y después **Enviar prueba**. Elige qué avisos quieres (geocercas, carga, mantenimiento, presión de neumáticos, vencimientos…).

## 9. Compartir el coche con otra persona

En **Más → Ajustes y cuenta → Compartir → Añadir cuenta** creas un usuario para tu pareja o un familiar y eliges qué puede hacer con cada coche: ver; ver y editar; ver y controlar; o ver, editar y controlar. No puede añadir coches ni ver tu cuenta de Ebro. Para dar acceso a un **gestor nuevo con sus propios coches** (un amigo con otro Ebro), el administrador lo crea en la consola (**Gestores → Crear gestor**) y le pasa el usuario y la contraseña; esa persona entra con ellos en la aplicación y puede cambiar la contraseña después.

## 10. Copias de seguridad

Lo imprescindible son tres cosas: la base de datos, los ficheros (facturas, fotos, tokens) y el `.env` (lleva la clave de cifrado). El guion `backup.sh` copia las tres en `backups/`, comprueba cada copia y borra las de más de 14 días; `restore.sh` las vuelve a poner. Se descargan una vez junto a los otros ficheros:

```bash
cd ~/evbro
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/backup.sh
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/restore.sh
bash backup.sh
```

Cada copia son tres ficheros con la fecha: `evbro-db-FECHA.sql.gz`, `evbro-data-FECHA.tgz` y `env-FECHA`. `FECHA` es el día de la copia, por ejemplo `2026-12-01` (una segunda copia del mismo día lleva también la hora: `2026-12-01-160000`). Para que se haga sola cada noche, añade esta línea con `crontab -e` (con el mismo usuario que usa Docker):

```
0 4 * * * cd $HOME/evbro && bash backup.sh >> $HOME/evbro/backup.log 2>&1
```

`backups/` está en el mismo ordenador: si se rompe el disco, se pierde con él. De vez en cuando, copia esa carpeta a otro disco o a la nube.

**Restaurar una copia.** Se pierde lo escrito después de la copia. Antes de tocar nada, el guion guarda la base de ahora en `backups/pre-restore-*.sql.gz` y, si algo falla, dice cómo volver a cargarla. La clave de cifrado de `.env` tiene que ser la de la copia; si no lo es, se para (copia antes `backups/env-FECHA` como `.env`). Cambia `FECHA` por la de tus ficheros (por ejemplo `2026-12-01`):

```bash
cd ~/evbro
bash restore.sh FECHA                 # dice lo que haría, sin tocar nada
bash restore.sh FECHA --data --yes    # la base de datos y los ficheros
```

En un servidor nuevo: instala EVbro (apartados 2 a 5) con el `.env` de la copia (`env-FECHA`), pon los tres ficheros en `~/evbro/backups/`, descarga `restore.sh` y ejecuta la segunda orden. Si la copia es de una versión anterior, la app pone la base al día sola al arrancar.

**A mano**, sin el guion, cargar una copia de la base de datos es esto (lo usa también el apartado 11):

```bash
cd ~/evbro
docker compose stop app
docker compose exec -T db dropdb -U evbro evbro && docker compose exec -T db createdb -U evbro evbro
gunzip -c backups/evbro-db-FECHA.sql.gz | docker compose exec -T db psql -q -U evbro -v ON_ERROR_STOP=1 evbro > /dev/null
docker compose up -d
```

Para **exportar tus datos** desde la propia app (sin tocar el servidor): **Más → Ajustes y cuenta → Cuenta → Tus datos → Descargar todo (ZIP)**. Ese ZIP se puede importar en otro servidor de EVbro.

**Cambiar la clave de cifrado.** Si crees que alguien ha podido ver tu `ENCRYPTION_KEY` (un `.env` copiado donde no debía, una copia de seguridad perdida), el guion `rotate-key.sh` la cambia por una nueva y vuelve a cifrar con ella todo lo que estaba cifrado, en la base de datos y en los ficheros. Necesita la clave actual: no sirve si la has perdido (apartado 12). Sin opciones solo simula, con EVbro en marcha, y dice qué cifraría; con `--yes` lo hace: para EVbro, copia la base de datos, los ficheros y `.env` en `backups/`, cifra de nuevo, escribe la clave nueva en `.env` y arranca. Tarda unos minutos y, si se corta, se termina volviendo a ejecutar la misma orden (no borres el fichero `.rotate-key.pending` mientras tanto: guarda la clave nueva). Al acabar, apunta la clave nueva de `.env` fuera del servidor: las copias anteriores siguen cifradas con la vieja.

```bash
cd ~/evbro
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/rotate-key.sh
bash rotate-key.sh          # simula: no cambia nada
bash rotate-key.sh --yes    # cambia la clave
```

## 11. Actualizar

**Lo normal**, cada vez que quieras actualizar (EVbro te avisa en **Ajustes → Sistema** cuando hay una versión nueva):

```bash
cd ~/evbro
bash actualizar.sh
```

Antes, mira en [CHANGELOG.md](https://github.com/jcortizronda/EVbro/blob/main/CHANGELOG.md) qué trae la versión nueva: si tiene el apartado **Cambios incompatibles**, sigue antes sus pasos. Si instalaste con `instalar.sh` ya tienes el guion; si instalaste a mano, descárgalo una vez:

```bash
cd ~/evbro
curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/actualizar.sh
```

`actualizar.sh` hace por ti, en orden:

1. Una copia de la base de datos en `backups/`, comprobada. Si sale mal, no sigue. Guarda las 5 últimas.
2. Descarga la versión nueva, la arranca y espera a que EVbro responda.
3. Te dice qué versión tenías y cuál tienes, dónde quedó la copia y cómo volver a la anterior si algo no va bien.
4. Si en GitHub hay una versión más nueva del propio `actualizar.sh`, te lo dice con la orden para descargarla. No se cambia solo: la actualización trae EVbro nuevo, pero este fichero es el que descargaste.

Si en ese momento la nube de Ebro no da datos, lo dice en una nota y da la actualización por buena: no es motivo para volver atrás. Si dice que EVbro no responde, mira `docker compose logs --tail 50 app` antes de volver a la versión anterior. Tus datos (en los volúmenes de Docker) y tu configuración (`.env`) no se tocan.

**No actualiza nunca solo**: lo ejecutas tú cuando quieras. El aviso de **Ajustes → Sistema** (solo para gestores, en la tarjeta **Versión**) sale de una pregunta que el servidor hace a GitHub, como mucho una vez al día, sobre cuál es la última versión publicada. Es anónima: no lleva nada tuyo ni de tu coche, y GitHub solo ve la IP de tu servidor. Si no la quieres, pon `UPDATE_CHECK=false` en `.env` y haz `docker compose up -d`.

### Si instalaste la versión 0.1.0 (una sola vez)

La 0.1.0 fue la primera copia publicada y no llevaba número de versión. Para pasar de ella a la actual:

1. **Haz una copia de seguridad** (apartado 10) y comprueba que termina con «ok».
2. **Las lecturas en bruto del coche se guardan ahora 90 días por defecto; en la 0.1.0 eran 365.** Si quieres conservar las de más de 90 días, **antes de actualizar** abre la consola, **Servidor → Historial guardado**, pon los días que quieras en «Telemetría en bruto (días)» y pulsa **Guardar**. Si no lo haces, la primera limpieza diaria las borra. Viajes, cargas, repostajes, mantenimiento y gastos guardan su propia copia y no se tocan.
3. **Descarga `actualizar.sh` y el `docker-compose.yml` nuevo** (el viejo se queda como `docker-compose.yml.anterior`; si le habías cambiado algo, vuelve a hacerlo en el nuevo):
   ```bash
   cd ~/evbro
   curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/actualizar.sh
   cp docker-compose.yml docker-compose.yml.anterior
   curl -fsSLO https://raw.githubusercontent.com/jcortizronda/EVbro/main/deploy/docker-compose.yml
   ```
4. **Actualiza:** `bash actualizar.sh`.

No hace falta ninguna clave ni contraseña nueva: conserva tu `ENCRYPTION_KEY`. Las sesiones abiertas siguen valiendo y no hay que volver a conectar la cuenta de Ebro: al arrancar, la versión nueva guarda su sesión cifrada en la base de datos, y cifra también el teléfono de la cuenta. Si tenías una cuenta de Ebro desconectada, se borran la contraseña y el PIN que guardaba. Al terminar, `actualizar.sh` dirá que la versión que tenías es «desconocida», con el commit `d8a7a6f` (u otro commit de la 0.1.0): es la 0.1.0. Esos pasos para volver atrás no sirven para la 0.1.0, cuya imagen ya no se puede descargar: guarda la copia del paso 1 hasta comprobar que todo va bien y, si algo falla, abre una incidencia. Si usabas una copia del repositorio hecha con `git clone`, vuelve a clonarlo en otra carpeta: el historial empieza de nuevo en la 2026.12.1 y `git pull` no sirve.

Si te saltas el paso 3, la actualización funciona igual y `actualizar.sh` te recuerda al terminar cómo cambiar el fichero: el nuevo trae la carpeta en memoria donde EVbro guarda ahora la sesión de la cuenta de Ebro, y opciones que el viejo no pasa a EVbro (sin él, lo que añadas a `.env`, como `NOMINATIM_CONTACT` o `UPDATE_CHECK=false`, no hace nada). En adelante, cuando el `CHANGELOG.md` diga que cambia `docker-compose.yml`, descárgalo igual antes de `bash actualizar.sh`.

### A mano, o quedarse en una versión

Sin el guion, es esto (con la copia del apartado 10 antes: una actualización no se deshace sola; la base de datos se pone al día sola al arrancar):

```bash
cd ~/evbro
docker compose pull && docker compose up -d
```

Para quedarte en una versión concreta, pon en `.env` la línea `EVBRO_TAG=` con la versión (por ejemplo `EVBRO_TAG=2026.12.1`, sin `v`; la tuya sale en Ajustes → Sistema y las que hay, en `CHANGELOG.md`), o `sha-` y las 7 primeras letras de un commit. Mientras esa línea tenga la versión que ya está en marcha (como queda tras volver atrás con los pasos que da `actualizar.sh`), `actualizar.sh` lo dice y no cambia nada: borra la línea para volver a seguir la última (`latest`).

### Cuando cambie la versión de PostgreSQL

`docker-compose.yml` fija la base de datos en PostgreSQL 16 (`postgres:16-alpine`, con soporte hasta noviembre de 2028). El día que el fichero pase a la 17, la base de datos **no arrancará** sobre los datos de la 16 (el registro de `evbro-db` dirá que los ficheros son de otra versión): una versión mayor de PostgreSQL no lee los datos de otra y hay que pasarlos con una copia. Ese día el `CHANGELOG.md` lo dirá en **Cambios incompatibles**. El camino será este (todavía no ha hecho falta): léelo entonces junto a las notas de esa versión.

1. **Con el fichero viejo todavía**, haz la copia del apartado 10 (`bash backup.sh`) y comprueba que termina con «ok».
2. Para todo: `docker compose down` (sin `-v`).
3. Guarda el volumen viejo en otro, por si hay que volver, y borra el original:
   ```bash
   docker volume create evbro_pg16_copia
   docker run --rm -v evbro_evbro_postgres_data:/de -v evbro_pg16_copia:/a alpine cp -a /de/. /a/
   docker volume rm evbro_evbro_postgres_data
   ```
4. Descarga el `docker-compose.yml` nuevo y arranca solo la base de datos, que se crea vacía con la versión nueva: `docker compose pull && docker compose up -d db`.
5. Carga la copia de la base de datos con las órdenes «A mano» del apartado 10 (el volumen de ficheros no cambia).

Para volver atrás: `docker compose down`, borra `evbro_evbro_postgres_data`, cópiale de nuevo `evbro_pg16_copia` (la misma orden del paso 3 al revés), vuelve a poner el `docker-compose.yml` anterior y `docker compose up -d`. Cuando todo funcione unos días, `docker volume rm evbro_pg16_copia`.

## 12. Si algo falla

| Síntoma | Qué mirar |
| :--- | :--- |
| Al arrancar: `failed to read .env: line N: unexpected character "@" in variable name` | En la línea N del `.env` el correo no está detrás de su `=`: ha quedado solo en una línea, o falta el `=`. Tiene que ser una sola línea, `LEGAL_CONTACT=tu@example.com` (apartado 4). El mismo mensaje con otro carácter (`"|"`, un espacio…) es lo mismo: una línea que no empieza por `NOMBRE=` |
| `evbro` se reinicia sin parar y el registro habla de la base de datos o de la contraseña | `POSTGRES_PASSWORD` lleva símbolos (`@`, `#`, `/`…): solo letras y números. Si la base de datos ya se creó con otra, vuelve a poner aquella, o empieza de cero (última fila) |
| `docker compose pull` dice `manifest unknown`, `not found` o `no matching manifest` | La versión de `EVBRO_TAG` en `.env` no existe (las que hay están en `CHANGELOG.md`; quita la línea para volver a `latest`), o el sistema del ordenador es de 32 bits (el mensaje dice `linux/arm/v7` o `linux/arm/v6`; `dpkg --print-architecture` dice `armhf`): EVbro necesita uno de 64 bits (apartado 1) |
| El mapa sale en gris (solo se ve el coche) y la consola del navegador muestra direcciones de mapa como `…/{z/2028/1498.png}` | Pasa con algunas versiones antiguas de Docker Compose, como la del Container Manager de Synology, y un `docker-compose.yml` anterior al 19-12-2026. Borra las dos líneas `MAP_TILE_URL=…` y `MAP_TILE_FALLBACK_URL=…` de `docker-compose.yml` (o cámbialo por el nuevo, apartado 11) y haz `docker compose up -d`. Después, en el navegador, borra los datos del sitio para que cargue la página nueva |
| La página no abre | `docker compose ps` (¿están los dos contenedores?) y `docker compose logs --tail 50 app` |
| «No se pudo iniciar sesión» al conectar la cuenta de Ebro | El teléfono va **sin prefijo** y el prefijo aparte (34 para España). La contraseña es la de la app oficial; quien entra siempre con un código por SMS puede que su cuenta de Ebro no tenga contraseña: hay que ponerle una antes de conectarla. Si la app oficial pidió verificación por SMS hace poco, espera unos minutos |
| Los datos no se actualizan | EVbro consulta la nube cada hora con el coche aparcado y cada minuto en marcha; no despierta el coche. **Ajustes → Conexiones → Canal del coche** debe decir «Escuchando»; si dice que está parado porque otra app usa la cuenta, cierra la otra app y pulsa **Reconectar**. Si la app oficial está abierta en el móvil, la nube solo mantiene una conexión en directo: la última que entra |
| No llegan los avisos al móvil | Hace falta HTTPS (apartado 7) y haberlos activado en ese dispositivo (apartado 8) |
| Perdí la clave `ENCRYPTION_KEY` | `rotate-key.sh` (apartado 10) no sirve aquí: necesita la clave vieja. Pon una nueva en `.env`, arranca y vuelve a conectar la cuenta de Ebro en Ajustes → Cuenta. Lo que estaba cifrado con la clave vieja no se recupera: la cuenta de Ebro, las contraseñas de las conexiones (MQTT, Traccar, Telegram…) y los **documentos, facturas y fotos** subidos, que habrá que volver a subir. Viajes, cargas, gastos y el resto del historial siguen ahí |
| Quiero empezar de cero | `docker compose down -v` borra **todo** (base de datos y ficheros). Sin `-v` solo para los contenedores |

## 13. Conectar Home Assistant (opcional)

EVbro puede enviar tus coches a Home Assistant por MQTT: aparecen solos, con sus sensores (batería, autonomía, puertas, cierre, carga…) y botones para mandarles órdenes. No hace falta tocar `.env`: cada gestor lo conecta desde la app.

1. **En Home Assistant, un servidor MQTT.** Lo más sencillo es el complemento **Mosquitto broker** (Ajustes → Complementos → Tienda de complementos → «Mosquitto broker» → Instalar → Iniciar). Si tu Home Assistant no tiene complementos (por ejemplo, instalado con Docker), sirve cualquier servidor MQTT, como Mosquitto en su propio contenedor. Después, en **Ajustes → Dispositivos y servicios**, añade la integración **MQTT** si no aparece sola.
2. **Un usuario para EVbro.** Con el complemento Mosquitto vale un usuario de Home Assistant: Ajustes → Personas → Usuarios → Añadir usuario (por ejemplo `evbro`, con su contraseña).
3. **En EVbro:** **Más → Ajustes y cuenta → Conexiones → Home Assistant (MQTT)**. Rellena **Broker** (la IP de Home Assistant, por ejemplo `192.168.1.10`), **Puerto** (`1883`), **Usuario** y **Contraseña** del paso 2. Deja marcados **Descubrimiento de Home Assistant** y **Activo**, pulsa **Probar conexión** y luego **Guardar**.
4. **En Home Assistant:** en Ajustes → Dispositivos y servicios → MQTT aparece un dispositivo por coche.

A tener en cuenta:
- **Abrir el coche desde Home Assistant** viene apagado. Se activa en esa misma pantalla, con **Permitir que Home Assistant abra el coche**, y te pide el PIN.
- **Si usabas la integración de Ebro para Home Assistant**, quítala antes: las entidades tienen los mismos nombres y saldrían repetidas (con «_2»). Además, las dos usan la única conexión en directo que la nube permite por cuenta; si otra app se la queda, EVbro se para y vuelve con **Reconectar** (Ajustes → Conexiones → Canal del coche).
- **Home Assistant en la misma red de casa** funciona tal cual. Si en `.env` pusiste `ALLOW_PRIVATE_LINKS=false`, solo se admiten direcciones públicas.
- **Para todo el servidor**, sin pasar por la app, están las líneas `MQTT_…` del bloque opcional de `.env.example`.

Qué guarda el servidor y quién lo ve: la página `/legal` de tu instalación.
