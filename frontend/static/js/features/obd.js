/* EVbro — «Lectura OBD» (Más → Lectura OBD, its own page): the car's data through a Bluetooth OBD adapter, read from the browser.
 *
 * Web Bluetooth (BLE only; Chrome and Edge on Android and computers, never on an iPhone) talks to an ELM327-compatible
 * adapter. Nothing goes to the server: the figures are only shown. The adapter can only be sent the commands in ALLOWED:
 * its own set-up and the standard mode 01 reads of ITEMS, the ones an S900 PHEV answered on 13-12-2026 (CAN 11 bit,
 * 500 kbit/s, ELM protocol 6). No fault clearing, no diagnostic sessions, no writes.
 *
 * «Elegir sensores» (its own window, modals/obd-pick.html) lets the person pick which figures to see and how: text, a bar, half a
 * dial or a whole dial, and whether it also goes to the chart of the last minutes. The window works on a copy: only «Guardar»
 * changes the page and keeps it on this device (`evbro_obd_layout`). Only what is shown is asked for, so
 * fewer figures read faster. «En directo» reads about every second; what hardly moves (`slow`) only every few rounds, and a
 * read nobody answers (the petrol engine while it is stopped) is only tried again every few rounds, so it does not slow the rest.
 * While the adapter is connected the screen is kept on (Screen Wake Lock), so the page is not put to sleep mid-reading. Going to
 * another page cuts the link: nothing keeps talking to the car unseen.
 *
 * For every account since 17-12-2026 (until then, only those with the «obd» preview of app/previews.py).
 */
(function () {
  'use strict';

  // Services of common BLE OBD adapters (Web Bluetooth only exposes the services listed when the device is chosen)
  const SERVICES = [0xfff0, 0xffe0, 0x18f0, 0xae30, 'e7810a71-73ae-499d-8c15-faa9aef0c3f2'];
  const SETUP = ['ATZ', 'ATE0', 'ATL0', 'ATS0', 'ATH1', 'ATSP6', 'ATST64', 'ATI', 'ATDPN'];
  const LIVE_MS = 1000;          // «En directo»: at most one round a second (a round takes what the adapter takes)
  const FULL_EVERY = 10;         // every tenth round, also what hardly moves and what did not answer
  const WINDOW_MS = 5 * 60000;   // the chart shows the last five minutes
  // The connection log: the start of every connection (how the adapter introduced itself and set up) is always kept, up to
  // LOG_KEEP entries; of the rest, the last LOG_MAX (about ten minutes of «En directo»). The window only shows the last LOG_SHOWN;
  // «Copiar registro» and «Descargar registro» give it whole.
  const LOG_MAX = 6000, LOG_KEEP = 400, LOG_SHOWN = 150;
  const STORE = 'evbro_obd_layout';

  // Which unit answered (11-bit response address)
  const UNITS = { '7E8': 'Centralita del motor', '7E9': 'Centralita del cambio', '7EA': 'Control híbrido', '7EB': 'Motor eléctrico 1',
    '7EC': 'Motor eléctrico 2', '7ED': 'Gestión de la batería', '7EE': 'Convertidor de 12 V' };

  const signed16 = (v) => (v >= 0x8000 ? v - 0x10000 : v);
  const u16 = (a, b) => 256 * a + b;
  const pct = (a) => a * 100 / 255;
  const trim = (a) => (a - 128) * 100 / 128;
  const num = (v, d) => (typeof fmtNum === 'function' ? fmtNum(v, d) : String(Math.round(v * 10 ** d) / 10 ** d));
  const hv = (d) => ({ volts: u16(d[2], d[3]) / 64, amps: signed16(u16(d[4], d[5])) / 10 });

  const GROUPS = ['Batería de alta tensión', 'Conducción', 'Motor de gasolina', 'Temperaturas', 'Presiones', 'Mezcla y emisiones',
    'Contadores y averías'];
  const VIEWS = { text: 'Texto', bar: 'Barra', half: 'Medio reloj', dial: 'Reloj' };
  const BATTERY = ['7ED'], ENGINE = ['7E8', '7EA'], DRIVE = ['7E8', '7E9', '7EA'];

  /** Every figure that can be shown. `cmd` is the mode 01 read (`cmds` when it needs two: `f` then gets { cmd: bytes });
   *  `f` turns the answer's data bytes (after `41 <pid>`; A = d[0]) into the figure; `need` how many bytes it uses; `prefer` the
   *  units to take it from, in order, when several answer. `range` is a dial's or a bar's scale: `fixed` keeps it, otherwise it
   *  grows with what is read; `zero` draws around zero. `slow`: hardly moves, read every few rounds. `views`: when not all of
   *  them make sense. `all`: `f` gets every unit's answer. The formulas are the standard ones (SAE J1979). */
  const ITEMS = [
    // High-voltage battery
    { key: 'soc', group: 0, label: 'Nivel de batería', unit: '%', dec: 1, cmd: '015B', need: 1, prefer: BATTERY, f: (d) => pct(d[0]), range: [0, 100], fixed: true },
    { key: 'power', group: 0, label: 'Potencia de la batería', unit: 'kW', dec: 1, cmd: '019A', need: 6, prefer: BATTERY,
      f: (d) => { const x = hv(d); return x.volts * x.amps / 1000; }, range: [-20, 40], zero: true, note: 'Negativa: carga la batería' },
    { key: 'volts', group: 0, label: 'Tensión de la batería', unit: 'V', dec: 1, cmd: '019A', need: 6, prefer: BATTERY, f: (d) => hv(d).volts, range: [250, 450] },
    { key: 'amps', group: 0, label: 'Corriente de la batería', unit: 'A', dec: 1, cmd: '019A', need: 6, prefer: BATTERY, f: (d) => hv(d).amps,
      range: [-50, 100], zero: true, note: 'Negativa: carga la batería' },
    { key: 'soce', group: 0, label: 'Salud de la batería', unit: '%', dec: 1, cmd: '01D2', need: 2, prefer: BATTERY, f: (d) => pct(d[1]), range: [0, 100], fixed: true, slow: true },
    // Driving
    { key: 'speed', group: 1, label: 'Velocidad', unit: 'km/h', dec: 0, cmd: '010D', need: 1, prefer: DRIVE, f: (d) => d[0], range: [0, 120] },
    // the pedal from the hybrid control (7EA): the petrol engine's unit (7E8) answers 0 % all the time, also driving (owner's log,
    // 16-12-2026: 7EA 0–56 %, 7E8 always 0). The second sensor (014A) only came from 7E8, always 0: taken out of the list
    { key: 'pedal', group: 1, label: 'Pedal del acelerador', unit: '%', dec: 0, cmd: '0149', need: 1, prefer: ['7EA', '7E8'], f: (d) => pct(d[0]), range: [0, 100], fixed: true },
    { key: 'v12', group: 1, label: 'Tensión de la batería de 12 V', unit: 'V', dec: 2, cmd: '0142', need: 2, prefer: ['7EA', '7E8'], f: (d) => u16(d[0], d[1]) / 1000, range: [11, 15] },
    { key: 'plug', group: 1, label: 'Tensión en la toma OBD', unit: 'V', dec: 1, cmd: 'ATRV', range: [11, 15], note: 'Medida por el adaptador' },
    { key: 'fuel', group: 1, label: 'Nivel de gasolina', unit: '%', dec: 1, cmd: '012F', need: 1, prefer: ENGINE, f: (d) => pct(d[0]), range: [0, 100], fixed: true, slow: true },
    { key: 'odo', group: 1, label: 'Cuentakilómetros', unit: 'km', dec: 1, cmd: '01A6', need: 4, prefer: ENGINE,
      f: (d) => (d[0] * 2 ** 24 + d[1] * 2 ** 16 + d[2] * 2 ** 8 + d[3]) / 10, slow: true, views: ['text'] },
    // Petrol engine
    { key: 'rpm', group: 2, label: 'Revoluciones', unit: 'rpm', dec: 0, cmd: '010C', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]) / 4, range: [0, 6000] },
    { key: 'boost', group: 2, label: 'Presión del turbo', unit: 'bar', dec: 2, cmds: ['010B', '0133'], need: 1, prefer: ENGINE,
      f: (m) => (m['010B'][0] - m['0133'][0]) / 100, range: [-1, 1.5], zero: true, note: 'Admisión menos atmosférica' },
    { key: 'map', group: 2, label: 'Presión de admisión', unit: 'kPa', dec: 0, cmd: '010B', need: 1, prefer: ENGINE, f: (d) => d[0], range: [0, 250] },
    { key: 'load', group: 2, label: 'Carga del motor', unit: '%', dec: 0, cmd: '0104', need: 1, prefer: ENGINE, f: (d) => pct(d[0]), range: [0, 100], fixed: true },
    { key: 'absload', group: 2, label: 'Carga absoluta del motor', unit: '%', dec: 0, cmd: '0143', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]) * 100 / 255, range: [0, 100] },
    { key: 'throttle', group: 2, label: 'Mariposa de admisión', unit: '%', dec: 1, cmd: '0111', need: 1, prefer: ENGINE, f: (d) => pct(d[0]), range: [0, 100], fixed: true },
    { key: 'throttleRel', group: 2, label: 'Mariposa, posición relativa', unit: '%', dec: 1, cmd: '0145', need: 1, prefer: ENGINE, f: (d) => pct(d[0]), range: [0, 100], fixed: true },
    { key: 'throttleB', group: 2, label: 'Mariposa, segunda pista', unit: '%', dec: 1, cmd: '0147', need: 1, prefer: ENGINE, f: (d) => pct(d[0]), range: [0, 100], fixed: true },
    { key: 'throttleCmd', group: 2, label: 'Mariposa, apertura solicitada', unit: '%', dec: 1, cmd: '014C', need: 1, prefer: ENGINE, f: (d) => pct(d[0]), range: [0, 100], fixed: true },
    { key: 'fuelRate', group: 2, label: 'Consumo de gasolina', unit: 'L/h', dec: 1, cmd: '015E', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]) / 20, range: [0, 15] },
    { key: 'fuelMass', group: 2, label: 'Consumo de gasolina (masa)', unit: 'g/s', dec: 2, cmd: '019D', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]) / 50, range: [0, 5] },
    { key: 'timing', group: 2, label: 'Avance del encendido', unit: '°', dec: 1, cmd: '010E', need: 1, prefer: ENGINE, f: (d) => d[0] / 2 - 64, range: [-10, 40] },
    { key: 'runtime', group: 2, label: 'Tiempo desde el arranque', unit: 's', dec: 0, cmd: '011F', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]), views: ['text'] },
    // Temperatures
    { key: 'coolant', group: 3, label: 'Temperatura del refrigerante', unit: '°C', dec: 0, cmd: '0105', need: 1, prefer: ['7E8', '7EA', '7E9'], f: (d) => d[0] - 40, range: [-20, 120], slow: true },
    { key: 'coolant1', group: 3, label: 'Refrigerante, sensor 1', unit: '°C', dec: 0, cmd: '0167', need: 3, prefer: ENGINE, f: (d) => d[1] - 40, range: [-20, 120], slow: true },
    { key: 'coolant2', group: 3, label: 'Refrigerante, sensor 2', unit: '°C', dec: 0, cmd: '0167', need: 3, prefer: ENGINE, f: (d) => d[2] - 40, range: [-20, 120], slow: true },
    { key: 'intake', group: 3, label: 'Temperatura de admisión', unit: '°C', dec: 0, cmd: '010F', need: 1, prefer: ENGINE, f: (d) => d[0] - 40, range: [-20, 80] },
    { key: 'ambient', group: 3, label: 'Temperatura exterior', unit: '°C', dec: 0, cmd: '0146', need: 1, prefer: ENGINE, f: (d) => d[0] - 40, range: [-20, 50], slow: true },
    { key: 'cat', group: 3, label: 'Temperatura del catalizador', unit: '°C', dec: 0, cmd: '013C', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]) / 10 - 40, range: [0, 900] },
    { key: 'gpf', group: 3, label: 'Temperatura del filtro de partículas', unit: '°C', dec: 0, cmd: '017C', need: 3, prefer: ENGINE, f: (d) => u16(d[1], d[2]) / 10 - 40, range: [0, 900] },
    // Pressures
    { key: 'baro', group: 4, label: 'Presión atmosférica', unit: 'kPa', dec: 0, cmd: '0133', need: 1, prefer: ENGINE, f: (d) => d[0], range: [80, 110], slow: true },
    { key: 'rail', group: 4, label: 'Presión de la rampa de gasolina', unit: 'bar', dec: 1, cmd: '0123', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]) / 10, range: [0, 350] },
    { key: 'evap', group: 4, label: 'Presión de vapores del depósito', unit: 'Pa', dec: 0, cmd: '0154', need: 2, prefer: ENGINE, f: (d) => signed16(u16(d[0], d[1])), range: [-5000, 5000], zero: true },
    { key: 'gpfDiff', group: 4, label: 'Filtro de partículas: presión diferencial', unit: 'kPa', dec: 2, cmd: '017A', need: 7, prefer: ENGINE, f: (d) => u16(d[1], d[2]) / 100, range: [0, 20] },
    { key: 'gpfIn', group: 4, label: 'Filtro de partículas: entrada', unit: 'kPa', dec: 1, cmd: '017A', need: 7, prefer: ENGINE, f: (d) => u16(d[3], d[4]) / 100, range: [80, 130] },
    { key: 'gpfOut', group: 4, label: 'Filtro de partículas: salida', unit: 'kPa', dec: 1, cmd: '017A', need: 7, prefer: ENGINE, f: (d) => u16(d[5], d[6]) / 100, range: [80, 130] },
    // Mixture and emissions
    { key: 'stft', group: 5, label: 'Corrección de mezcla a corto plazo', unit: '%', dec: 1, cmd: '0106', need: 1, prefer: ENGINE, f: (d) => trim(d[0]), range: [-25, 25], zero: true },
    { key: 'ltft', group: 5, label: 'Corrección de mezcla a largo plazo', unit: '%', dec: 1, cmd: '0107', need: 1, prefer: ENGINE, f: (d) => trim(d[0]), range: [-25, 25], zero: true },
    { key: 'ltft2', group: 5, label: 'Corrección secundaria a largo plazo', unit: '%', dec: 1, cmd: '0156', need: 1, prefer: ENGINE, f: (d) => trim(d[0]), range: [-25, 25], zero: true },
    { key: 'lambdaCmd', group: 5, label: 'Lambda solicitada', unit: '', dec: 3, cmd: '0144', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]) * 2 / 65536, range: [0.5, 2] },
    { key: 'lambda1', group: 5, label: 'Sonda lambda 1', unit: '', dec: 3, cmd: '0134', need: 4, prefer: ENGINE, f: (d) => u16(d[0], d[1]) * 2 / 65536, range: [0.5, 2] },
    { key: 'lambda1mA', group: 5, label: 'Sonda lambda 1: corriente', unit: 'mA', dec: 2, cmd: '0134', need: 4, prefer: ENGINE, f: (d) => u16(d[2], d[3]) / 256 - 128, range: [-5, 5], zero: true },
    { key: 'o2v', group: 5, label: 'Sonda lambda 2: tensión', unit: 'V', dec: 2, cmd: '0115', need: 1, prefer: ENGINE, f: (d) => d[0] / 200, range: [0, 1.1], fixed: true },
    { key: 'egrCmd', group: 5, label: 'Recirculación de gases (EGR) solicitada', unit: '%', dec: 1, cmd: '012C', need: 1, prefer: ENGINE, f: (d) => pct(d[0]), range: [0, 100], fixed: true },
    { key: 'egrErr', group: 5, label: 'Desviación de la recirculación (EGR)', unit: '%', dec: 1, cmd: '012D', need: 1, prefer: ENGINE, f: (d) => trim(d[0]), range: [-25, 25], zero: true },
    { key: 'purge', group: 5, label: 'Purga de vapores del depósito', unit: '%', dec: 1, cmd: '012E', need: 1, prefer: ENGINE, f: (d) => pct(d[0]), range: [0, 100], fixed: true },
    // Counters and faults (across every unit that answers)
    { key: 'mil', group: 6, label: 'Testigo de avería', unit: '', dec: 0, cmd: '0101', need: 1, all: true, slow: true, views: ['text'],
      f: (list) => (list.some((d) => d[0] & 0x80) ? 1 : 0), text: (v) => (v ? 'Encendido' : 'Apagado') },
    { key: 'dtcs', group: 6, label: 'Códigos de avería registrados', unit: '', dec: 0, cmd: '0101', need: 1, all: true, slow: true, views: ['text'],
      f: (list) => list.reduce((sum, d) => sum + (d[0] & 0x7f), 0), note: 'Suma de todas las centralitas' },
    { key: 'distClear', group: 6, label: 'Distancia desde el último borrado de averías', unit: 'km', dec: 0, cmd: '0131', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]), slow: true, views: ['text'] },
    { key: 'warmups', group: 6, label: 'Ciclos de calentamiento desde el último borrado', unit: '', dec: 0, cmd: '0130', need: 1, prefer: ENGINE, f: (d) => d[0], slow: true, views: ['text'] },
    { key: 'distMil', group: 6, label: 'Distancia con el testigo de avería encendido', unit: 'km', dec: 0, cmd: '0121', need: 2, prefer: ENGINE, f: (d) => u16(d[0], d[1]), slow: true, views: ['text'] },
  ];
  /** What each figure means, in plain words and with what is usual, for the «i» button in its corner (and in «Elegir sensores»). The
   *  usual values are the common ones for a petrol turbo engine with direct injection and a plug-in hybrid battery. */
  const INFO = {
    soc: 'Estado de carga de la batería de alta tensión, la que mueve el coche en modo eléctrico. 100 % equivale a carga completa. Debe coincidir, con pequeñas diferencias, con el porcentaje que muestra EVbro.',
    power: 'Potencia instantánea de la batería de alta tensión. Positiva: la batería entrega energía (tracción, climatización o carga de la batería de 12 V). Negativa: la batería recibe energía (frenada regenerativa, descensos o carga). Con el coche encendido y detenido suele ser inferior a 1 kW.',
    volts: 'Tensión de la batería de alta tensión. Depende del estado de carga y varía unos voltios al acelerar o al cargar, lo cual es normal.',
    amps: 'Corriente de la batería de alta tensión. Positiva: descarga (consumo). Negativa: carga (frenada regenerativa o recarga). El producto de tensión y corriente es la potencia.',
    soce: 'Valor que comunica la batería y que corresponde, previsiblemente, a su estado de salud: capacidad actual respecto a la de origen. 100 % equivale a una batería nueva. Es un valor orientativo: el fabricante no documenta este dato.',
    speed: 'Velocidad del coche según sus propios sensores. Puede ser ligeramente inferior a la del cuadro de instrumentos, que suele indicar algo de más.',
    pedal: 'Posición del pedal del acelerador: 0 % corresponde al pedal en reposo. Es habitual que no alcance el 100 % aunque se pise a fondo.',
    v12: 'Tensión de la batería de 12 V, que alimenta el alumbrado, la pantalla y las centralitas, medida por el propio coche. Con el coche encendido lo normal es de 13,5 a 14,8 V, porque la batería de alta tensión la está cargando. Con el coche apagado, de 12,4 a 12,8 V; por debajo de 12 V conviene revisarla.',
    plug: 'Tensión de 12 V medida por el adaptador en la toma OBD. Permite compararla con la que comunica el coche; una diferencia de unas décimas es normal.',
    fuel: 'Nivel del depósito de gasolina: 100 % equivale a depósito lleno.',
    odo: 'Kilometraje total del coche, igual que en el cuadro de instrumentos.',
    rpm: 'Régimen del motor de gasolina, en revoluciones por minuto. 0 indica que el motor está parado, situación habitual en este coche cuando circula en modo eléctrico. Al ralentí suele girar a unas 1.000 rpm, algo más con el motor frío.',
    boost: 'Presión de sobrealimentación del turbo: presión en la admisión menos presión atmosférica. 0 indica que no hay sobrealimentación, como con el motor parado. Un valor negativo indica depresión en la admisión, lo normal sin acelerar. En aceleraciones fuertes puede superar 1 bar.',
    map: 'Presión absoluta en el colector de admisión del motor de gasolina. Con el motor parado coincide con la presión atmosférica, unos 100 kPa (1.000 hPa, y menos cuanto mayor es la altitud). Sin acelerar es inferior, porque el motor aspira; al acelerar, el turbo la eleva por encima. Lo que excede de la atmosférica es la presión del turbo.',
    load: 'Carga calculada del motor de gasolina: proporción de su capacidad que se está utilizando en ese momento. Al ralentí, entre un 15 y un 30 %; a plena carga, cerca del 100 %.',
    absload: 'Carga absoluta del motor de gasolina: aire admitido en cada ciclo respecto al de un motor sin turbo. Con el turbo en funcionamiento puede superar el 100 %.',
    throttle: 'Apertura de la mariposa de admisión, la válvula que regula el aire que entra en el motor de gasolina. La controla la centralita del motor, no el pedal de forma directa. Cerrada no suele indicar 0, sino un valor bajo.',
    throttleRel: 'Apertura de la mariposa respecto a su posición de reposo: 0 % equivale a cerrada.',
    throttleB: 'Segundo sensor de posición de la mariposa, que permite al coche verificar el primero. Sigue al primero con otra escala.',
    throttleCmd: 'Apertura de la mariposa solicitada por la centralita del motor. Normalmente coincide casi con la posición real.',
    fuelRate: 'Consumo instantáneo de gasolina, en litros por hora. 0 con el motor parado; al ralentí, entre 0,5 y 1 L/h aproximadamente.',
    fuelMass: 'Consumo instantáneo de gasolina, en gramos por segundo. Un litro de gasolina pesa unos 750 g.',
    timing: 'Avance del encendido: grados de giro del cigüeñal antes del punto muerto superior en los que salta la chispa. La centralita lo ajusta de forma continua; no requiere seguimiento.',
    runtime: 'Tiempo de funcionamiento del motor desde el último arranque, en segundos.',
    coolant: 'Temperatura del líquido refrigerante del motor de gasolina. En frío coincide con la temperatura exterior; a temperatura de servicio, entre 85 y 105 °C. Valores claramente superiores a 105 °C no son normales.',
    coolant1: 'Sensor principal de temperatura del refrigerante (el motor dispone de varios). Es el que sube al calentarse el motor, hasta unos 90 °C en marcha.',
    coolant2: 'Segundo sensor de temperatura del refrigerante. Previsiblemente mide la salida del radiador: con el motor frío indica casi la temperatura exterior y sube cuando el motor supera unos 90 °C y se abre el termostato.',
    intake: 'Temperatura del aire de admisión del motor de gasolina, tras el turbo y su intercooler. Suele estar unos grados por encima de la exterior; más con el coche detenido al sol o tras un uso intenso del turbo.',
    ambient: 'Temperatura exterior medida por el coche. Con el coche detenido al sol o con el motor caliente puede indicar de más.',
    cat: 'Temperatura del catalizador, el componente del escape que depura los gases. En marcha lo normal es entre 400 y 800 °C. Puede tratarse de un valor calculado por la centralita más que medido.',
    gpf: 'Temperatura del filtro de partículas del escape. Durante su regeneración supera los 600 °C, lo cual es normal.',
    baro: 'Presión atmosférica. Al nivel del mar ronda los 101 kPa (1.013 hPa) y disminuye algo más de 1 kPa por cada 100 m de altitud. Por eso, con el motor parado, la presión de admisión indica el mismo valor.',
    rail: 'Presión de inyección en la rampa de gasolina. Con inyección directa es muy elevada: de unos 40 bar al ralentí a más de 200 bar a plena carga. Con el motor parado desciende de forma gradual.',
    evap: 'Presión en el sistema de recuperación de vapores del depósito de gasolina, en pascales. Variaciones de unos cientos de pascales son normales.',
    gpfDiff: 'Presión diferencial del filtro de partículas: presión antes del filtro menos presión después. Un valor alto indica acumulación de hollín; el coche regenera el filtro de forma automática cuando las condiciones lo permiten.',
    gpfIn: 'Presión de los gases de escape a la entrada del filtro de partículas.',
    gpfOut: 'Presión de los gases de escape a la salida del filtro de partículas.',
    stft: 'Corrección de mezcla a corto plazo: ajuste inmediato de la gasolina inyectada para lograr una combustión correcta. Oscila de forma continua en torno a 0, lo cual es normal.',
    ltft: 'Corrección de mezcla a largo plazo, aprendida por la centralita. Lo ideal es un valor cercano a 0; una desviación permanente superior al 10 % puede indicar una anomalía, como una entrada de aire.',
    ltft2: 'Corrección a largo plazo asociada a la sonda posterior al catalizador. Suele estar cerca de 0.',
    lambdaCmd: 'Relación aire-gasolina solicitada por la centralita (lambda). 1 corresponde a la mezcla exacta para quemar toda la gasolina. Por debajo de 1 la mezcla es rica (aceleración fuerte); por encima, pobre.',
    lambda1: 'Relación aire-gasolina medida en el escape antes del catalizador. Debe mantenerse muy próxima a la solicitada.',
    lambda1mA: 'Corriente de la sonda lambda anterior al catalizador, a partir de la cual se calcula la mezcla. Dato de interés técnico; no requiere seguimiento en el uso diario.',
    o2v: 'Tensión de la sonda posterior al catalizador. Con el catalizador en buen estado se mantiene bastante estable; si oscila de forma continua, el catalizador puede estar deteriorado.',
    egrCmd: 'Apertura solicitada de la válvula de recirculación de gases de escape (EGR), que devuelve parte de los gases a la admisión para reducir las emisiones. Con frecuencia es 0.',
    egrErr: 'Diferencia entre la apertura solicitada y la real de la válvula EGR. Lo normal es un valor cercano a 0.',
    purge: 'Apertura de la válvula de purga, que conduce los vapores del depósito al motor para quemarlos. Varía de forma continua, lo cual es normal.',
    mil: 'Testigo de avería del motor (luz amarilla del cuadro de instrumentos). Encendido indica que el coche ha registrado una avería relacionada con las emisiones; se recomienda acudir a un taller.',
    dtcs: 'Número de códigos de avería registrados, sumando todas las centralitas que responden. Lo normal es 0. Esta función no los borra.',
    distClear: 'Distancia recorrida desde el último borrado de códigos de avería, por ejemplo en un taller. En un coche recién adquirido, un valor bajo indica un borrado reciente.',
    warmups: 'Ciclos de calentamiento del motor desde el último borrado de códigos de avería.',
    distMil: 'Distancia recorrida con el testigo de avería encendido. Lo normal es 0.',
  };
  const BY_KEY = Object.fromEntries(ITEMS.map((i) => [i.key, i]));
  const cmdsOf = (item) => item.cmds || [item.cmd];
  // The closed list of what may be sent: the set-up, the adapter's own voltage and the mode 01 reads above
  const ALLOWED = new Set([...SETUP, 'ATRV', ...ITEMS.flatMap(cmdsOf).filter((c) => /^01[0-9A-F]{2}$/.test(c))]);

  /** What is shown when nothing was chosen yet: power, speed and battery on half dials and on the chart, the engine's
   *  revolutions, turbo and pedal on bars, and the rest as text. */
  const DEFAULT_LAYOUT = {
    power: { view: 'half', chart: true }, speed: { view: 'half', chart: true }, soc: { view: 'half', chart: true },
    rpm: { view: 'bar' }, boost: { view: 'bar' }, pedal: { view: 'bar' },
    volts: { view: 'text' }, amps: { view: 'text' }, soce: { view: 'text' }, v12: { view: 'text' }, plug: { view: 'text' },
    odo: { view: 'text' }, fuel: { view: 'text' }, ambient: { view: 'text' }, coolant: { view: 'text' },
  };

  function loadLayout() {
    try {
      const raw = JSON.parse(localStorage.getItem(STORE) || 'null');
      if (raw && typeof raw === 'object') {
        const out = {};
        Object.entries(raw).forEach(([k, v]) => {
          const item = BY_KEY[k];
          if (!item || !v || !VIEWS[v.view]) return;
          out[k] = { view: (item.views || Object.keys(VIEWS)).includes(v.view) ? v.view : 'text', chart: !!v.chart && !item.views };
        });
        return out;
      }
    } catch (e) { /* a broken store is the default */ }
    return JSON.parse(JSON.stringify(DEFAULT_LAYOUT));
  }
  let layout = loadLayout();
  function saveLayout() { try { localStorage.setItem(STORE, JSON.stringify(layout)); } catch (e) { /* private mode: kept for this visit */ } }
  const shown = () => ITEMS.filter((i) => layout[i.key]);

  /** An ELM327 answer with headers on (ATH1, ATS0, CAN 11 bit) → { responseAddress: payload bytes }, with the ISO-TP
   *  first and consecutive frames of a long answer put together. */
  function parseFrames(text) {
    const out = {}, size = {};
    for (const raw of String(text).split(/[\r\n]+/)) {
      const line = raw.replace(/\s+/g, '').toUpperCase();
      if (!/^7[0-9A-F]{2}(?:[0-9A-F]{2})+$/.test(line)) continue;
      const addr = line.slice(0, 3);
      const b = line.slice(3).match(/../g).map((h) => parseInt(h, 16));
      const kind = b[0] >> 4;
      if (kind === 0) { out[addr] = b.slice(1, 1 + (b[0] & 0x0f)); size[addr] = out[addr].length; }
      else if (kind === 1 && b.length > 1) { size[addr] = ((b[0] & 0x0f) << 8) | b[1]; out[addr] = b.slice(2); }
      else if (kind === 2 && out[addr]) out[addr] = out[addr].concat(b.slice(1));
    }
    Object.keys(out).forEach((a) => { out[a] = out[a].slice(0, size[a]); });
    return out;
  }

  /** The data bytes of a mode 01 answer to `pid`, per unit that gave it. */
  function mode01(text, pid) {
    const res = {};
    Object.entries(parseFrames(text)).forEach(([addr, b]) => { if (b[0] === 0x41 && b[1] === pid) res[addr] = b.slice(2); });
    return res;
  }

  // ───────────────────────── Bluetooth link ─────────────────────────
  let device = null, writer = null, buffer = '', waiter = null, live = false, busy = false, rounds = 0;
  let wakeLock = null;
  const logLines = [];           // { text, keep, cut: entries left out right after it }
  let logKeep = false, logKept = 0, logCutFirst = 0, logPainted = false;
  const samples = [];            // { t, <key>: figure } of the last WINDOW_MS
  const latest = {};             // <key>: { value, from }
  const missed = {};             // <cmd>: rounds in a row without an answer
  const enc = new TextEncoder(), dec = new TextDecoder();

  /** Adds a line to the log. While a connection starts (`logKeep`), and for errors, it is kept for good; the rest drops out
   *  oldest first, leaving a mark of how many lines went there. */
  function log(line, keep = false) {
    const kept = (logKeep || keep) && logKept < LOG_KEEP;
    logLines.push({ text: `${new Date().toLocaleTimeString()} ${line}`, keep: kept, cut: 0 });
    if (kept) logKept += 1;
    if (logLines.length - logKept > LOG_MAX) {
      const at = logLines.findIndex((e) => !e.keep);
      const gone = logLines.splice(at, 1)[0];
      if (at > 0) logLines[at - 1].cut += 1 + gone.cut;
      else logCutFirst += 1 + gone.cut;
    }
    if (!logPainted) { logPainted = true; requestAnimationFrame(paintLog); }
  }
  const cutMark = (n) => t('… {p0} líneas descartadas …', { p0: n });
  /** The whole log, as text: what is copied and downloaded. */
  function logText() {
    const out = logCutFirst ? [cutMark(logCutFirst)] : [];
    logLines.forEach((e) => { out.push(e.text); if (e.cut) out.push(cutMark(e.cut)); });
    return out.join('\n');
  }
  /** On screen, only while «Registro de la conexión» is open: the kept start and the last lines. */
  function paintLog() {
    logPainted = false;
    const el = byId('obdLog');
    const box = el && el.closest('details');
    if (!el || (box && !box.open)) return;
    const firstShown = Math.max(0, logLines.length - LOG_SHOWN);
    const out = [];
    logLines.forEach((e, n) => {
      if (n < firstShown && !e.keep) return;
      if (n === firstShown && n > 0 && !logLines[n - 1].keep) out.push(t('… (el registro completo se obtiene al copiarlo o descargarlo) …'));
      out.push(e.text);
    });
    el.textContent = out.join('\n');
  }
  function status(text, tone) {
    const el = byId('obdStatus');
    if (!el) return;
    el.textContent = text;
    el.dataset.tone = tone || '';
  }
  /** Not connected: only «Conectar». Connected: the reads and «Desconectar». */
  function buttons(connected) {
    const show = (id, on) => { const b = byId(id); if (b) b.hidden = !on; };
    show('obdConnect', !connected);
    ['obdRead', 'obdLive', 'obdDisconnect'].forEach((id) => show(id, connected));
    if (!connected) { const l = byId('obdLive'); if (l) l.textContent = t('En directo'); }
  }

  // ───────────────────────── the screen stays on while connected ─────────────────────────
  async function keepAwake() {
    if (!('wakeLock' in navigator) || !writer || document.hidden || wakeLock) return;
    try {
      wakeLock = await navigator.wakeLock.request('screen');
      wakeLock.addEventListener('release', () => { wakeLock = null; showAwake(); });
    } catch (e) { log(`wake lock: ${e && e.name}`, true); }
    showAwake();
  }
  function letSleep() {
    if (wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; }
    showAwake();
  }
  function showAwake() { const el = byId('obdAwake'); if (el) el.hidden = !(wakeLock && writer); }
  // The browser lets go of it when the page is hidden: asked again on coming back, while still connected
  document.addEventListener('visibilitychange', () => { if (!document.hidden && writer) keepAwake(); });

  function onData(event) {
    buffer += dec.decode(event.target.value);
    if (buffer.includes('>') && waiter) { const w = waiter; waiter = null; const text = buffer; buffer = ''; w(text); }
  }

  /** Sends one allowed command and waits for the adapter's prompt (`>`). */
  async function send(cmd, ms = 4000) {
    if (!ALLOWED.has(cmd)) throw new Error(`not allowed: ${cmd}`);
    buffer = '';
    const answer = new Promise((resolve) => {
      waiter = resolve;
      setTimeout(() => { if (waiter === resolve) { waiter = null; resolve(`${buffer} [timeout]`); } }, ms);
    });
    const bytes = enc.encode(`${cmd}\r`);
    for (let i = 0; i < bytes.length; i += 20) {       // the smallest BLE packet carries 20 bytes
      const chunk = bytes.slice(i, i + 20);
      if (writer.properties.writeWithoutResponse) await writer.writeValueWithoutResponse(chunk);
      else await writer.writeValueWithResponse(chunk);
    }
    const text = (await answer).replace('>', '').trim();
    log(`→ ${cmd}\n← ${text.replace(/\r/g, ' | ')}`);
    return text;
  }

  /** The characteristic to write to and the one that notifies the answers: preferably both from the same service. */
  async function pickCharacteristics(server) {
    let anyNotify = null, anyWrite = null;
    for (const service of await server.getPrimaryServices()) {
      let n = null, w = null;
      for (const c of await service.getCharacteristics()) {
        const props = ['read', 'write', 'writeWithoutResponse', 'notify', 'indicate'].filter((k) => c.properties[k]);
        log(`${service.uuid} · ${c.uuid} · ${props.join(',')}`);
        if (!n && (c.properties.notify || c.properties.indicate)) n = c;
        if (!w && (c.properties.write || c.properties.writeWithoutResponse)) w = c;
      }
      anyNotify = anyNotify || n; anyWrite = anyWrite || w;
      if (n && w) return { notify: n, write: w };
    }
    return { notify: anyNotify, write: anyWrite };
  }

  /** Why this browser may not reach the adaptor, in words that say what to do: {text, block} (`block`: it has no Bluetooth at all,
   *  so «Conectar» stays off), or null. Samsung Internet (the browser of Samsung phones, and of the app installed from it) is
   *  named: a user with it saw no list of adaptors (18-12-2026), and «Chrome» alone did not tell him that the browser he was in
   *  was another one. Where it does offer Bluetooth, the advice is given and «Conectar» stays on. */
  function browserProblem() {
    const ua = navigator.userAgent || '';
    const block = !navigator.bluetooth;
    if (/iPhone|iPad|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) {
      return { block, text: t('En iPhone y iPad ningún navegador puede conectar con el adaptador. Utiliza un móvil Android o un ordenador con Chrome o Edge.') };
    }
    if (/SamsungBrowser/.test(ua)) {
      return { block, text: t('Abre EVbro en Chrome para usar la lectura OBD: con el navegador de Samsung el adaptador no suele aparecer. Si instalaste EVbro en el móvil desde ese navegador, instálalo también desde Chrome.') };
    }
    if (block) return { block, text: t('Este navegador no admite Bluetooth. Utiliza Chrome o Edge en Android o en un ordenador.') };
    return null;
  }

  async function connect() {
    const problem = browserProblem();
    if (problem && problem.block) {
      status(problem.text, 'bad');
      return;
    }
    try {
      status(t('Selecciona el adaptador en la lista (suele figurar como Vlink, iCar u OBD).'));
      device = await navigator.bluetooth.requestDevice({ acceptAllDevices: true, optionalServices: SERVICES });
      logKeep = true;
      log(`device: ${device.name || '?'}`);
      device.addEventListener('gattserverdisconnected', () => {
        live = false; writer = null; buttons(false); letSleep();
        status(t('El adaptador se ha desconectado.'), 'bad'); log('disconnected', true);
      });
      status(t('Conectando…'));
      const found = await pickCharacteristics(await device.gatt.connect());
      if (!found.notify || !found.write) {
        status(t('Conectado, pero el adaptador no es compatible. El registro de la conexión indica qué servicios ofrece.'), 'bad');
        log('no notify/write characteristic', true);
        device.gatt.disconnect();
        return;
      }
      writer = found.write;
      found.notify.addEventListener('characteristicvaluechanged', onData);
      await found.notify.startNotifications();
      status(t('Configurando el adaptador…'));
      for (const cmd of SETUP) await send(cmd, cmd === 'ATZ' ? 6000 : 3000);
      logKeep = false;
      buttons(true);
      keepAwake();
      samples.length = 0;
      Object.keys(latest).forEach((k) => delete latest[k]);
      Object.keys(missed).forEach((k) => delete missed[k]);
      status(t('Conectado. Pulsa «En directo» para iniciar la lectura continua.'), 'ok');
      await readRound(true);
    } catch (e) {
      // The browser's own list was closed, or it showed nothing to choose: say what makes an adaptor appear in it
      if (e && e.name === 'NotFoundError') status(t('No se ha seleccionado ningún adaptador. Si no aparecía en la lista: tiene que ser de Bluetooth de bajo consumo (BLE), el coche tiene que estar en contacto, el Bluetooth y la ubicación del móvil activados y ninguna otra app conectada al adaptador.'));
      else status(t('No se pudo conectar con el adaptador. Comprueba que está conectado a la toma OBD y que no está vinculado a otro dispositivo.'), 'bad');
      logKeep = false;
      log(`error: ${e && e.name} ${e && e.message}`, true);
      if (device && device.gatt.connected) device.gatt.disconnect();
    }
  }

  // ───────────────────────── reading ─────────────────────────
  /** One round: what is shown, except, between full rounds, what hardly moves and what did not answer lately. */
  async function readRound(full) {
    if (busy || !writer) return;
    busy = true;
    try {
      const items = shown();
      const wanted = new Set();
      items.forEach((i) => cmdsOf(i).forEach((c) => {
        if (full || (!i.slow && (missed[c] || 0) < 2)) wanted.add(c);
      }));
      const answers = {};
      for (const cmd of ITEMS.flatMap(cmdsOf).filter((c, n, all) => all.indexOf(c) === n && wanted.has(c))) {
        const text = await send(cmd);
        if (cmd === 'ATRV') {
          const m = text.match(/(\d+(?:[.,]\d+)?)\s*V/i);
          answers[cmd] = m ? { adapter: parseFloat(m[1].replace(',', '.')) } : {};
        } else answers[cmd] = mode01(text, parseInt(cmd.slice(2), 16));
        missed[cmd] = Object.keys(answers[cmd]).length ? 0 : (missed[cmd] || 0) + 1;
      }
      const sample = { t: Date.now() };
      items.forEach((i) => {
        const cmds = cmdsOf(i);
        if (!cmds.every((c) => c in answers)) return;            // not read this round: keeps what it had
        let value = null, from = null;
        try {
          if (i.cmd === 'ATRV') { value = answers.ATRV.adapter ?? null; from = 'adapter'; }
          else if (i.all) {
            const list = Object.values(answers[i.cmd]).filter((d) => d.length >= i.need);
            if (list.length) value = i.f(list);
          } else {
            const pick = (c) => {
              const got = answers[c];
              const addr = [...(i.prefer || []), ...Object.keys(got)].find((a) => got[a] && got[a].length >= i.need);
              return addr ? [addr, got[addr]] : [null, null];
            };
            if (i.cmds) {
              const parts = cmds.map(pick);
              if (parts.every(([a]) => a)) { value = i.f(Object.fromEntries(cmds.map((c, n) => [c, parts[n][1]]))); from = parts[0][0]; }
            } else {
              const [addr, bytes] = pick(i.cmd);
              if (addr) { value = i.f(bytes); from = addr; }
            }
          }
        } catch (e) { value = null; }
        latest[i.key] = { value: Number.isFinite(value) ? value : null, from };
        if (Number.isFinite(value)) sample[i.key] = value;
      });
      samples.push(sample);
      while (samples.length && samples[0].t < Date.now() - WINDOW_MS) samples.shift();
      paint();
      status(t('Última lectura: {p0}.', { p0: new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' }) }), 'ok');
    } catch (e) {
      status(t('Lectura interrumpida. Vuelve a conectar el adaptador.'), 'bad');
      log(`error: ${e && e.message}`, true);
    } finally { busy = false; }
  }

  async function toggleLive() {
    live = !live;
    const btn = byId('obdLive');
    if (btn) btn.textContent = live ? t('Parar') : t('En directo');
    while (live && writer) {
      const t0 = Date.now();
      rounds += 1;
      await readRound(rounds % FULL_EVERY === 0);
      await new Promise((r) => setTimeout(r, Math.max(0, LIVE_MS - (Date.now() - t0))));
    }
    if (btn) btn.textContent = t('En directo');
  }

  // ───────────────────────── showing the figures ─────────────────────────
  const fmtValue = (i, v) => (v === null || v === undefined ? '--' : (i.text ? t(i.text(v)) : `${num(v, i.dec)}${i.unit ? ` ${i.unit}` : ''}`));
  const roundUp = (v, step) => Math.ceil(v / step) * step;
  const niceStep = (span) => { const p = 10 ** Math.floor(Math.log10(Math.max(span, 1e-9))); return span / p > 5 ? p * 2 : (span / p > 2 ? p : p / 2); };
  const endLabel = (v) => num(v, Math.abs(v % 1) > 1e-9 ? 1 : 0);

  /** A dial's or a bar's scale: the item's own, which only grows with what has been read in this connection (so a needle never
   *  jumps because the scale moved under it), or stays as it is when `fixed`. */
  function range(i) {
    if (!i.range) return [0, 1];
    if (i.fixed) return i.range;
    const seen = samples.map((s) => s[i.key]).filter((v) => v !== undefined);
    let [lo, hi] = i.range;
    if (!seen.length) return [lo, hi];
    const step = niceStep(hi - lo);
    const mn = Math.min(...seen), mx = Math.max(...seen);
    if (mn < lo) lo = -roundUp(-mn, step);
    if (mx > hi) hi = roundUp(mx, step);
    return [lo, hi];
  }

  /** The chart's scale: around what was read (at least a tenth of the item's scale tall), so a figure that moves a little is not
   *  a flat line; around zero for what goes both ways. */
  function chartRange(i) {
    const seen = samples.map((s) => s[i.key]).filter((v) => v !== undefined);
    const [rlo, rhi] = i.range || [0, 1];
    if (!seen.length) return [rlo, rhi];
    let lo = Math.min(...seen), hi = Math.max(...seen);
    if (i.zero) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
    const minSpan = (rhi - rlo) / 10;
    if (hi - lo < minSpan) { const mid = (hi + lo) / 2; lo = mid - minSpan / 2; hi = mid + minSpan / 2; }
    // a figure that never goes under its scale's floor (a speed of 0) is not drawn with a scale below it
    if (!i.zero && lo < rlo && Math.min(...seen) >= rlo) { hi += rlo - lo; lo = rlo; }
    if (i.fixed) { lo = Math.max(rlo, lo); hi = Math.min(rhi, hi); }
    const step = niceStep(hi - lo);
    return [Math.floor(lo / step) * step, Math.ceil(hi / step) * step];
  }

  const SVG = 'http://www.w3.org/2000/svg';
  // half a dial: from the left end over the top to the right end; a whole dial: 270°, open at the bottom
  const GEOM = { half: { cx: 50, cy: 48, r: 40, start: Math.PI, sweep: Math.PI, box: '0 0 100 54' },
    dial: { cx: 50, cy: 50, r: 40, start: 0.75 * Math.PI, sweep: 1.5 * Math.PI, box: '0 0 100 88' } };
  const arcPoint = (g, f) => { const a = g.start + g.sweep * Math.min(1, Math.max(0, f)); return [g.cx + g.r * Math.cos(a), g.cy + g.r * Math.sin(a)]; };
  function arcPath(g, f0, f1) {
    const a = Math.max(0, Math.min(f0, f1)), b = Math.min(1, Math.max(f0, f1));
    if (b - a < 1e-4) return '';
    const [x0, y0] = arcPoint(g, a), [x1, y1] = arcPoint(g, b);
    return `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${g.r} ${g.r} 0 ${g.sweep * (b - a) > Math.PI ? 1 : 0} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
  }

  function noteOf(i) {
    const l = latest[i.key];
    if (l && l.value === null) return t('Sin respuesta: puede requerir el coche en marcha');
    if (i.note) return t(i.note);
    if (l && l.from && UNITS[l.from]) return t('Fuente: {p0}', { p0: t(UNITS[l.from]) });
    return '';
  }

  function chartBox(board) {
    const box = document.createElement('div');
    box.className = 'obd-chart'; box.id = 'obdChartBox'; box.hidden = true;
    const title = document.createElement('p'); title.className = 'obd-chart-title'; title.textContent = t('Últimos 5 minutos');
    const canvas = document.createElement('canvas'); canvas.id = 'obdChart';
    const hint = document.createElement('p'); hint.className = 'obd-muted obd-chart-hint'; hint.textContent = t('Pulsa sobre el gráfico para ver los valores de cada instante.');
    box.append(title, canvas, hint);
    board.appendChild(box);
    canvas.addEventListener('pointerdown', onChartPointer);
    canvas.addEventListener('pointermove', onChartPointer);
    canvas.addEventListener('pointerleave', offChart);
    canvas.addEventListener('pointerup', (e) => { if (e.pointerType !== 'mouse') offChart(); });
  }

  function dialEl(view) {
    const el = document.createElement('figure');
    el.className = view === 'dial' ? 'obd-dial obd-dial-dial' : 'obd-dial obd-dial-half';
    const svg = document.createElementNS(SVG, 'svg');
    svg.setAttribute('viewBox', GEOM[view].box);
    svg.setAttribute('aria-hidden', 'true');
    const track = document.createElementNS(SVG, 'path');
    track.setAttribute('class', 'obd-dial-track');
    track.setAttribute('d', arcPath(GEOM[view], 0, 1));
    const bar = document.createElementNS(SVG, 'path'); bar.setAttribute('class', 'obd-dial-bar');
    const zero = document.createElementNS(SVG, 'line'); zero.setAttribute('class', 'obd-dial-zero');
    svg.append(track, bar, zero);
    const value = document.createElement('strong'); value.className = 'obd-dial-value';
    const caption = document.createElement('figcaption'); caption.className = 'obd-dial-label';
    const ends = document.createElement('span'); ends.className = 'obd-dial-ends';
    el.append(svg, value, caption, ends);
    return el;
  }

  function barEl() {
    const el = document.createElement('div');
    el.className = 'obd-bar';
    el.setAttribute('role', 'group');      // named by its figure (paint); the «i» inside stays reachable
    const head = document.createElement('div'); head.className = 'obd-bar-head';
    const label = document.createElement('span'); label.className = 'obd-label';
    const value = document.createElement('strong'); value.className = 'obd-bar-value';
    head.append(label, value);
    const track = document.createElement('div'); track.className = 'obd-bar-track';
    const fill = document.createElement('div'); fill.className = 'obd-bar-fill';
    const zero = document.createElement('div'); zero.className = 'obd-bar-zero';
    track.append(fill, zero);
    const ends = document.createElement('div'); ends.className = 'obd-bar-ends';
    const lo = document.createElement('span'), note = document.createElement('span'), hi = document.createElement('span');
    note.className = 'obd-note';
    ends.append(lo, note, hi);
    el.append(head, track, ends);
    return el;
  }

  function tileEl() {
    const el = document.createElement('div');
    el.className = 'obd-tile';
    const l = document.createElement('span'); l.className = 'obd-label';
    const v = document.createElement('strong'); v.className = 'obd-value';
    const n = document.createElement('span'); n.className = 'obd-note';
    el.append(l, v, n);
    return el;
  }

  /** Builds the board for the chosen figures: half dials first, then whole dials, bars, the chart, and the figures as text. */
  function buildBoard() {
    const board = byId('obdBoard');
    if (!board) return;
    board.replaceChildren();
    const order = { half: 0, dial: 1, bar: 2, text: 4 };
    const items = shown().sort((a, b) => order[layout[a.key].view] - order[layout[b.key].view] || ITEMS.indexOf(a) - ITEMS.indexOf(b));
    const wantsChart = items.some((i) => layout[i.key].chart);
    let chartPlaced = false;
    items.forEach((i) => {
      const view = layout[i.key].view;
      if (view === 'text' && wantsChart && !chartPlaced) { chartBox(board); chartPlaced = true; }
      const el = view === 'half' || view === 'dial' ? dialEl(view) : (view === 'bar' ? barEl() : tileEl());
      const name = el.querySelector('.obd-dial-label') || el.querySelector('.obd-label');
      name.textContent = t(i.label);
      el.appendChild(infoButton(i));              // in the figure's top right corner (css/features/obd.css)
      el.dataset.key = i.key;
      el.dataset.group = String(i.group);
      board.appendChild(el);
    });
    if (wantsChart && !chartPlaced) chartBox(board);
    paint();
  }

  /** Puts the latest figures on the board. */
  function paint() {
    const board = byId('obdBoard');
    if (!board) return;
    shown().forEach((i) => {
      const el = board.querySelector(`[data-key="${i.key}"]`);
      if (!el) return;
      const l = latest[i.key];
      const v = l ? l.value : null;
      const text = l ? fmtValue(i, v) : '--';
      const view = layout[i.key].view;
      if (view === 'text') {
        el.querySelector('.obd-value').textContent = text;
        el.querySelector('.obd-note').textContent = l ? noteOf(i) : '';
        return;
      }
      const [lo, hi] = range(i);
      const f = (x) => (x - lo) / (hi - lo);
      const base = i.zero ? f(0) : 0;
      el.classList.toggle('is-negative', !!i.zero && v !== null && v < 0);
      el.setAttribute('aria-label', `${t(i.label)}: ${text}`);
      if (view === 'bar') {
        el.querySelector('.obd-bar-value').textContent = text;
        const fill = el.querySelector('.obd-bar-fill');
        const clamp = (x) => Math.max(0, Math.min(1, x));
        const a = v === null ? base : clamp(Math.min(base, f(v))), b = v === null ? base : clamp(Math.max(base, f(v)));
        fill.style.left = `${(a * 100).toFixed(1)}%`;
        fill.style.width = `${((b - a) * 100).toFixed(1)}%`;
        const zero = el.querySelector('.obd-bar-zero');
        zero.hidden = !i.zero;
        if (i.zero) zero.style.left = `${(clamp(base) * 100).toFixed(1)}%`;
        const [loEl, noteEl, hiEl] = el.querySelectorAll('.obd-bar-ends span');
        loEl.textContent = endLabel(lo); hiEl.textContent = endLabel(hi);
        noteEl.textContent = l ? noteOf(i) : '';
        return;
      }
      const g = GEOM[view];
      el.querySelector('.obd-dial-bar').setAttribute('d', v === null ? '' : arcPath(g, base, f(v)));
      const zero = el.querySelector('.obd-dial-zero');
      if (i.zero) {
        const [x0, y0] = arcPoint(g, base);
        zero.setAttribute('x1', x0.toFixed(2)); zero.setAttribute('y1', y0.toFixed(2));
        zero.setAttribute('x2', (g.cx + (x0 - g.cx) * 0.72).toFixed(2)); zero.setAttribute('y2', (g.cy + (y0 - g.cy) * 0.72).toFixed(2));
      }
      el.querySelector('.obd-dial-value').textContent = text;
      el.querySelector('.obd-dial-ends').textContent = `${endLabel(lo)} · ${endLabel(hi)}`;
    });
    const hint = byId('obdSignHint');
    if (hint) hint.hidden = !(layout.power && layout.power.view !== 'text');
    drawChart();
  }

  // ───────────────────────── chart of the last minutes ─────────────────────────
  let pointerT = null;           // the time a finger is on, or null for «now»
  const tokenOf = (i) => (i.key === 'power' ? '--accent-violet' : (i.group === 0 ? '--accent-green' : (i.group === 2 ? '--accent-amber' : null)));

  /** One strip per chosen figure, each with its own scale (a kW and a km/h on one plot would need two scales). */
  function drawChart() {
    const canvas = byId('obdChart');
    const wrap = byId('obdChartBox');
    if (!canvas || !wrap) return;
    const strips = shown().filter((i) => layout[i.key].chart);
    const pts = samples.filter((s) => s.t >= Date.now() - WINDOW_MS);
    wrap.hidden = !strips.length || pts.length < 2;
    if (wrap.hidden || typeof setupChartCanvas !== 'function') return;
    const scale = textScale();
    const headH = Math.round(20 * scale), plotH = 48, gap = 10, axisH = Math.round(18 * scale);
    const total = strips.length * (headH + plotH) + (strips.length - 1) * gap + axisH;
    const { ctx, width, height } = setupChartCanvas(canvas, total, { fallbackWidth: 300, round: true });
    const colors = chartThemeColors();
    const minT = pts[0].t, maxT = pts[pts.length - 1].t;
    ctx.font = chartFont(11, scale);
    const scales = strips.map((i) => chartRange(i));
    const left = Math.ceil(Math.max(...scales.flat().map((v) => ctx.measureText(endLabel(v)).width))) + 8;
    const plotW = width - left - 6;
    const xOf = (ms) => left + plotW * ((ms - minT) / (maxT - minT));
    const at = pointerT === null ? pts[pts.length - 1]
      : pts.reduce((best, s) => (Math.abs(s.t - pointerT) < Math.abs(best.t - pointerT) ? s : best), pts[0]);

    strips.forEach((i, n) => {
      const [lo, hi] = scales[n];
      const top = n * (headH + plotH + gap) + headH;
      const yOf = (v) => top + plotH * (1 - (Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo));
      const token = tokenOf(i);
      const color = token ? themeColor(token) : themeAccent();
      // its name and its figure at the line (or now), in the text's ink, after a stroke of its colour
      ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.lineCap = 'round';
      ctx.beginPath(); ctx.moveTo(left + 1, top - headH / 2); ctx.lineTo(left + 15, top - headH / 2); ctx.stroke();
      ctx.fillStyle = colors.text; ctx.font = chartFont(12, scale, '600'); ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      ctx.fillText(`${t(i.label)}: ${fmtValue(i, at[i.key])}`, left + 21, top - headH / 2);
      // its scale on two hairlines, and the zero of what goes both ways
      ctx.lineWidth = 1; ctx.strokeStyle = colors.grid; ctx.font = chartFont(11, scale); ctx.textAlign = 'right';
      const guides = [[hi, top], [lo, top + plotH]];
      if (i.zero && lo < 0 && hi > 0) guides.push([0, yOf(0)]);
      const room = 16 * scale;            // a label closer than this to the top or bottom one would sit on it
      guides.forEach(([value, y]) => {
        ctx.beginPath(); ctx.moveTo(left, Math.round(y) + 0.5); ctx.lineTo(left + plotW, Math.round(y) + 0.5); ctx.stroke();
        if (value !== hi && value !== lo && (y - top < room || top + plotH - y < room)) return;
        ctx.textBaseline = value === hi ? 'top' : (value === lo ? 'bottom' : 'middle');
        ctx.fillText(endLabel(value), left - 5, value === hi ? y - 1 : (value === lo ? y + 1 : y));
      });
      const drawn = pts.filter((s) => s[i.key] !== undefined).map((s) => [xOf(s.t), yOf(s[i.key])]);
      if (drawn.length < 2) return;
      // a faint area to the zero (or to the floor) under a 2 px line
      const floor = i.zero && lo < 0 && hi > 0 ? yOf(0) : top + plotH;
      ctx.beginPath(); ctx.moveTo(drawn[0][0], floor); drawn.forEach(([x, y]) => ctx.lineTo(x, y));
      ctx.lineTo(drawn[drawn.length - 1][0], floor); ctx.closePath();
      ctx.fillStyle = token ? themeColor(token, 0.14) : themeAccent(0.14); ctx.fill();
      ctx.beginPath(); drawn.forEach(([x, y], j) => (j === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
      ctx.lineWidth = 2; ctx.lineJoin = 'round'; ctx.strokeStyle = color; ctx.stroke();
    });
    // the line where the finger is
    if (pointerT !== null) {
      const x = Math.round(xOf(at.t)) + 0.5;
      ctx.strokeStyle = colors.text; ctx.lineWidth = 1;
      ctx.beginPath(); ctx.moveTo(x, headH); ctx.lineTo(x, height - axisH); ctx.stroke();
    }
    // the clock at both ends
    const clock = (ms) => new Date(ms).toLocaleTimeString(I18n.locale, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    ctx.fillStyle = colors.text; ctx.font = chartFont(11, scale); ctx.textBaseline = 'bottom';
    ctx.textAlign = 'left'; ctx.fillText(clock(minT), left, height - 1);
    ctx.textAlign = 'right'; ctx.fillText(clock(maxT), left + plotW, height - 1);
    const now = pts[pts.length - 1];
    canvas.setAttribute('role', 'img');
    canvas.setAttribute('aria-label', t('Gráfico de los últimos minutos. Valores actuales: {p0}.', {
      p0: strips.map((i) => `${t(i.label)} ${fmtValue(i, now[i.key])}`).join(', ') }));
    canvas._obd = { left, plotW, minT, maxT };
  }

  /** A finger (or the mouse) on the chart shows the figures at that moment, with a line; letting go goes back to «now». */
  function onChartPointer(e) {
    const canvas = byId('obdChart');
    const g = canvas && canvas._obd;
    if (!g) return;
    const x = e.clientX - canvas.getBoundingClientRect().left;
    pointerT = g.minT + Math.min(1, Math.max(0, (x - g.left) / g.plotW)) * (g.maxT - g.minT);
    drawChart();
  }
  function offChart() { pointerT = null; drawChart(); }

  // ───────────────────────── «Elegir sensores» ─────────────────────────
  let draft = null;              // the window's copy of the layout: the page only changes on «Guardar»
  const copyOf = (x) => JSON.parse(JSON.stringify(x));

  /** The list of every figure, by group, one line each: a tick to show it, its name with its «i», how (text, bar, half a dial, a
   *  dial) and whether it also goes to the chart. A head line names the last two columns, so the lines need no words of their own. */
  function buildPicker() {
    const box = byId('obdPickList');
    if (!box || !draft) return;
    box.replaceChildren();
    const head = document.createElement('div'); head.className = 'obd-pick-head'; head.setAttribute('aria-hidden', 'true');
    [t('Dato'), t('Formato'), t('Gráfico')].forEach((text) => { const s = document.createElement('span'); s.textContent = text; head.appendChild(s); });
    box.appendChild(head);
    GROUPS.forEach((name, g) => {
      const title = document.createElement('p'); title.className = 'obd-pick-group'; title.textContent = t(name);
      box.appendChild(title);
      ITEMS.filter((i) => i.group === g).forEach((i) => {
        const row = document.createElement('div'); row.className = 'obd-pick-row'; row.dataset.key = i.key;
        row.classList.toggle('is-off', !draft[i.key]);
        const cell = document.createElement('div'); cell.className = 'obd-pick-name';
        const on = document.createElement('label'); on.className = 'obd-pick-on';
        const check = document.createElement('input'); check.type = 'checkbox'; check.checked = !!draft[i.key]; check.dataset.role = 'on';
        const text = document.createElement('span'); text.textContent = t(i.label);
        on.append(check, text);
        cell.append(on, infoButton(i));
        const select = document.createElement('select'); select.className = 'form-control'; select.dataset.role = 'view';
        select.setAttribute('aria-label', t('Formato: {p0}', { p0: t(i.label) }));
        (i.views || Object.keys(VIEWS)).forEach((v) => {
          const o = document.createElement('option'); o.value = v; o.textContent = t(VIEWS[v]); select.appendChild(o);
        });
        select.value = draft[i.key] ? draft[i.key].view : (i.views ? i.views[0] : 'text');
        const chartCell = document.createElement('span'); chartCell.className = 'obd-pick-chart';
        if (!i.views) {
          const chart = document.createElement('input'); chart.type = 'checkbox'; chart.dataset.role = 'chart';
          chart.checked = !!(draft[i.key] && draft[i.key].chart);
          chart.setAttribute('aria-label', t('Gráfico: {p0}', { p0: t(i.label) }));
          // the word only shows with large text, where the head line with the columns' names is not shown (css/features/obd.css)
          const word = document.createElement('span'); word.className = 'obd-pick-chart-word'; word.textContent = t('Gráfico');
          word.setAttribute('aria-hidden', 'true');
          chartCell.append(chart, word);
        }
        row.append(cell, select, chartCell);
        box.appendChild(row);
      });
    });
  }

  function onPickChange(e) {
    const row = e.target.closest('.obd-pick-row');
    if (!row || !draft) return;
    const key = row.dataset.key;
    const on = row.querySelector('[data-role="on"]').checked;
    const view = row.querySelector('[data-role="view"]').value;
    const chart = row.querySelector('[data-role="chart"]');
    if (on) draft[key] = { view, chart: !!(chart && chart.checked) };
    else delete draft[key];
    row.classList.toggle('is-off', !on);
  }

  function openPicker() {
    const modal = byId('obdPickModal');
    if (!modal) return;
    wire();
    draft = copyOf(layout);
    buildPicker();
    modal.classList.add('open');
    const list = byId('obdPickList'); if (list) list.scrollTop = 0;
  }
  function closePicker() {
    draft = null;
    const modal = byId('obdPickModal');
    if (modal) modal.classList.remove('open');
  }
  /** «Guardar»: the copy becomes the page's layout, is kept on this device and the board is rebuilt. */
  function savePicker() {
    if (draft) { layout = draft; saveLayout(); buildBoard(); }
    closePicker();
  }
  /** «Por defecto»: the default, in the window only; «Guardar» keeps it. */
  function resetLayout() {
    draft = copyOf(DEFAULT_LAYOUT);
    buildPicker();
  }

  function disconnect() {
    live = false;
    letSleep();
    if (device && device.gatt.connected) device.gatt.disconnect();
  }

  async function copyLog() {
    try { await navigator.clipboard.writeText(logText()); showToast(t('Registro copiado.'), 'success', 2500); }
    catch (e) { showToast(t('No se pudo copiar el registro. Mantenlo pulsado para copiarlo manualmente.'), 'warning'); }
  }

  /** The whole log as a text file on the device: easier to send than a long text copied by hand. */
  function downloadLog() {
    const d = new Date(), two = (n) => String(n).padStart(2, '0');
    const name = `evbro-obd-${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}-${two(d.getHours())}${two(d.getMinutes())}.txt`;
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([logText() + '\n'], { type: 'text/plain' }));
    a.download = name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 4000);
  }

  // ───────────────────────── «i»: what a figure means ─────────────────────────
  function infoButton(i) {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'obd-info-btn'; b.dataset.info = i.key; b.textContent = 'i';
    b.setAttribute('aria-label', t('Información: {p0}', { p0: t(i.label) }));
    return b;
  }

  /** Explains the figure, with what it reads now when connected. */
  function showInfo(key) {
    const i = BY_KEY[key];
    if (!i || !INFO[key]) return;
    const l = latest[key];
    let text = t(INFO[key]);
    if (l && l.value !== null) {
      const from = l.from && UNITS[l.from] ? ` (${t('Fuente: {p0}', { p0: t(UNITS[l.from]) })})` : '';
      text += `\n\n${t('Valor actual: {p0}', { p0: fmtValue(i, l.value) })}${from}`;
    }
    alertDialog(text, { title: t(i.label) });
  }
  function onInfoClick(e) {
    const b = e.target.closest('.obd-info-btn');
    if (b) { e.preventDefault(); showInfo(b.dataset.info); }
  }

  let wired = false;
  function wire() {
    if (wired) return;
    wired = true;
    const list = byId('obdPickList');
    if (list) { list.addEventListener('change', onPickChange); list.addEventListener('click', onInfoClick); }
    const b = byId('obdBoard'); if (b) b.addEventListener('click', onInfoClick);
    const box = byId('obdLog') && byId('obdLog').closest('details'); if (box) box.addEventListener('toggle', paintLog);
  }

  /** The page is shown (core/navigation.js): the board as chosen, and a word when the browser has no Bluetooth. */
  function onShow() {
    wire();
    const problem = browserProblem();
    if (problem) {
      status(problem.text, 'bad');
      const c = byId('obdConnect'); if (c && problem.block) c.disabled = true;
    }
    buildBoard();
  }
  if (typeof registerTab === 'function') registerTab('obd', onShow);
  // Leaving the page ends the reading and the link: nothing keeps talking to the car unseen
  if (typeof onTabLeave === 'function') onTabLeave('obd', () => { closePicker(); disconnect(); });

  // The buttons call these without waiting: this file switches its own buttons on and off (core/actions.js would keep a button
  // disabled until its action ends, and «En directo» runs until «Parar»)
  const later = (fn) => () => { fn(); };
  window.Obd = { connect: later(connect), readOnce: later(() => readRound(true)), toggleLive: later(toggleLive), disconnect,
    openPicker, savePicker, cancelPicker: closePicker, resetLayout, copyLog, downloadLog,
    _send: send, _log: log, _parseFrames: parseFrames, _mode01: mode01, _allowed: () => [...ALLOWED] };
})();
