# Registro de cambios

Versiones por fecha: `AAAA.MM.N` es la N-ª versión publicada ese mes. La imagen de cada una es `ghcr.io/jcortizronda/evbro:AAAA.MM.N`;
antes de actualizar, haz la copia de seguridad (`docs/instalacion.md`, apartado 10): las migraciones no se deshacen solas.

Cada versión ordena sus cambios en estos apartados (solo los que tenga): **Cambios incompatibles** (lo que exige algún paso al
actualizar), **Novedades**, **Mejoras**, **Correcciones** y **Seguridad**.

## 2026.12.3 — 2026-12-19

### Novedades

- **Todas las marcas, siempre disponibles:** al conectar la cuenta del coche se puede elegir Ebro, Omoda · Jaecoo, Chery o Lepas
  sin configurar nada. La opción `EXTRA_BRANDS_ENABLED` desaparece; si la tenías en `.env`, puedes quitarla (se ignora).
- **Coches Lepas** (L6 y L8 PHEV), como el resto de marcas de la plataforma.
- **Restablecer la contraseña o el PIN de la cuenta del coche en Omoda, Jaecoo, Chery y Lepas**, como ya se podía en Ebro: desde
  «¿No la recuerdas?» en los diálogos de cambiarlos. Estas marcas piden resolver un captcha de Alibaba Cloud, que se muestra
  aislado del resto de la aplicación, y envían el código por SMS o, si la cuenta entra con correo, por correo.

### Mejoras

- **Ver la contraseña mientras se escribe** en todos los formularios que la piden (entrar, recuperar y cambiar la contraseña,
  correo, cuentas asociadas, borrar la cuenta y la cuenta del coche). Se vuelve a ocultar al enviar o cerrar.
- **Consola → Gestores → «Bloqueos de entrada»:** muestra cuántas entradas están frenadas por intentos fallidos y permite quitar
  esos bloqueos sin reiniciar el servidor. Queda anotado en el registro de la consola.
- **Lectura OBD:** con el navegador de Samsung indica que se abra EVbro en Chrome, en iPhone explica que ningún navegador puede
  usar Bluetooth, y si el adaptador no aparece en la lista explica qué necesita para aparecer.
- **`deploy/.env.example` ordenado en tres bloques** (obligatorio, recomendado para acceder desde fuera de casa y opcional);
  `instalar.sh` lo rellena igual.
- **Guía de instalación:** nuevo apartado 13, cómo conectar Home Assistant.
- **Aviso legal (versión 2026-12-18):** habla de todas las marcas, no solo de Ebro, e indica cuándo interviene el captcha de
  Alibaba Cloud. Cada cuenta lo verá y aceptará una vez en su siguiente inicio de sesión.

### Correcciones

- **Mapa en gris con versiones antiguas de Docker Compose**, como la del Container Manager de Synology: la dirección de los mapas
  llegaba mal formada al contenedor. El `docker-compose.yml` nuevo lo evita. Quien ya tenga instalado EVbro debe sustituir su
  `docker-compose.yml` por el de esta versión (`actualizar.sh` avisa y da las órdenes); `.env` no se toca. Si dejaste
  `MAP_TILE_FALLBACK_URL` vacía para quitar el servidor de mapas de respaldo, ahora se escribe `MAP_TILE_FALLBACK_URL=none`.
  Gracias al usuario que lo reportó.

## 2026.12.2 — 2026-12-18

### Mejoras

- **Canal en directo con el coche, siempre activado.** Antes venía desactivado y había que activarlo en `.env` con
  `CAR_MQTT_ENABLED`. Esa opción desaparece y el canal funciona en todas las instalaciones. Gracias a él, el coche confirma cada
  orden (abrir, cerrar, clima, ventanillas…) o dice por qué no ha podido, y los cambios de puertas, cierre, cable y motor se ven
  al momento. Si ya lo tenías activado, no notarás ningún cambio. Si otra aplicación usa la misma cuenta en directo, como la
  integración de Ebro para Home Assistant, EVbro le deja la conexión y se reconecta cuando pulses **Sincronizar** (en el aviso de
  Inicio o en Ajustes → Cuenta) o **Reconectar** (en Ajustes → Conexiones → Canal del coche).

## 2026.12.1 — 2026-12-17

Primera versión numerada. Sustituye a la 0.1.0. Para una instalación nueva basta con seguir `docs/instalacion.md` o ejecutar
`instalar.sh`.

### Cambios incompatibles

Afectan a quien actualiza desde la 0.1.0. El procedimiento completo, con las órdenes, está en `docs/instalacion.md`, apartado 11.

- **Copia de seguridad previa.** La base de datos se actualiza con 35 migraciones que no se pueden deshacer, y la imagen de la
  0.1.0 ya no está disponible: la copia es la única forma de volver atrás.
- **Lecturas en bruto: 90 días de conservación por defecto** (antes, 365). Si nunca fijaste los plazos en la consola (Servidor →
  Historial guardado), la primera limpieza diaria borra las de más de 90 días. Viajes, cargas, repostajes, mantenimiento y gastos
  no se ven afectados. Para conservar más, fija el plazo **antes** de actualizar.
- **Nuevos `actualizar.sh` y `docker-compose.yml`.** Descárgalos antes de actualizar. `.env` y `ENCRYPTION_KEY` no cambian; con el
  `docker-compose.yml` antiguo la aplicación arranca, pero las opciones nuevas de `.env` no se aplican.
- **Cuentas de Ebro desconectadas:** se eliminan la contraseña y el PIN que conservaban. Las conectadas siguen funcionando sin
  volver a iniciar sesión.
- **Aviso legal nuevo** (versión 2026-12-14): cada cuenta lo verá una vez.
- **Consola de administración** reorganizada en cuatro pestañas: Gestores, Servidor, Catálogo y Registro. Las cuentas de gestor
  se crean en Gestores.
- **Historial del repositorio reiniciado.** Si usas una copia hecha con `git clone`, vuelve a clonarlo: `git pull` no funcionará.
- **Licencia:** EVbro pasa de la AGPL-3.0 a la [Elastic License 2.0](LICENSE). Puedes instalarlo, usarlo y modificarlo en tu
  servidor; ofrecerlo a terceros como servicio requiere permiso del autor.

### Novedades

- **Coches de Omoda, Jaecoo y Chery** de la misma plataforma, con su ficha de modelo, el plan de mantenimiento de su manual y solo
  los mandos que tiene cada coche. En los coches eléctricos desaparece todo lo relativo al combustible.
- **Lectura OBD** (Más → Lectura OBD): datos del coche en tiempo real con un adaptador OBD Bluetooth de bajo consumo, desde Chrome
  en Android o en ordenador.
- **Instalación y actualización guiadas:** `instalar.sh` instala con una sola orden; `actualizar.sh` copia la base de datos,
  actualiza e indica cómo volver atrás. Ajustes → Sistema avisa cuando hay una versión nueva.
- **Imagen para ARM de 64 bits** (Raspberry Pi y placas similares), además de la de PC.
- **Tu mes y Tu año** en Estadísticas: resúmenes con gráficas y una imagen para compartir.
- **Gráfica de cada viaje** (Viajes → Ver trazado): batería, depósito, velocidad y funcionamiento del motor de gasolina.
- **Batería a una hora:** indicas la hora de salida y el porcentaje deseado, y EVbro programa la carga para tenerlo a tiempo.
- **Gasolineras cercanas** con precios de España, Francia, Italia y Portugal, histórico diario y tus descuentos; en Energía,
  «¿Gasolina o enchufe?» calcula hasta qué precio del kWh compensa cargar.
- **Financiación del coche** (Coches → Compra), con lo pagado y lo pendiente en Costes.
- **Confort programado** ampliado: volante, asientos y «Calentar todo», además del clima.
- **Compartir la posición** del coche durante un tiempo limitado, y **parte amistoso** digital firmado por los dos conductores.
- **Avisarme:** un aviso pasado un tiempo desde que aparcas o desde que empieza una carga.

### Mejoras

- Detección de viajes más fiable con lecturas tardías, sin cobertura, en atascos o tras un reinicio.
- Consumos separados en eléctrico (EV), con motor (HEV) y combinado, marcados como aproximados cuando hay pocos datos.
- Cargas: inicio estimado cuando se detectan tarde, coste repartido por franjas horarias, pérdidas de carga y registro de las
  cargas rápidas.
- Cálculo revisado de la salud de la batería.
- Zona horaria propia de cada cuenta para la carga, la tarifa y la climatización programadas.
- Interfaz más uniforme, rápida y accesible (lector de pantalla, contraste, texto ampliado), con el inglés y el portugués
  revisados.

### Correcciones

- Dos coches en la misma cuenta ya no mezclan sus datos en pantalla.
- La ventana del PIN ya no envía la orden dos veces ni conserva el PIN al cerrarse.
- La lectura tomada al desenchufar ya no altera el resultado de la carga, y una carga sin energía en un lugar con tarifa ya no
  figura como gratuita.
- Traccar: la conexión en directo funciona también con servidores indicados por su IP.
- Borrar un coche durante una lectura ya no detiene las lecturas de los demás.
- Una importación con una fila errónea se deshace por completo.

### Seguridad

- La sesión y el teléfono de la cuenta de Ebro se guardan cifrados; la sesión en uso solo está en memoria.
- Las sesiones de EVbro caducan a los 180 días, y Ajustes → Cuenta muestra qué tiene acceso a la cuenta.
- Más protección frente a intentos de acceso, y límites a lo que se sube o importa.
- Al buscador de direcciones se le envían las coordenadas redondeadas a unos 10 m.
- La consola de administración ve recuentos, no bastidores, y permite fijar plazos de conservación de los datos.

