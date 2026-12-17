"""«Novedades»: what is new for the person using EVbro, newest first (Ajustes → Sistema, and once on Inicio after a new one).

One entry per improvement a person would notice, written for them: a short title and one sentence, in Spanish, English and
Portuguese. It ships with the code, so an installation only lists what it has. The extensions of an installation add their own
(`NEWS` in the module, app/extensions), and `NEWS_VISIBLE(session, user)` decides who sees them (for example, only the accounts that have that feature).

**Adding one:** when something a person uses changes, put an entry at the top of `NEWS` with today's date and a new `id`. The
CHANGELOG is still the list for whoever installs EVbro (versions, steps); this one is for whoever uses it.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

from sqlalchemy.ext.asyncio import AsyncSession

from app import extensions, i18n
from app.db.models import AppUser

_LOGGER = logging.getLogger("app.services.news")
LANGUAGES = ("es", "en", "pt")

NEWS: List[Dict[str, Any]] = [
    {"id": "2026-12-17-lectura-obd", "date": "2026-12-17",
     "title": {"es": "Lectura OBD", "en": "OBD reading", "pt": "Leitura OBD"},
     "text": {"es": "En Más → Lectura OBD ves datos del coche en directo con un adaptador OBD Bluetooth, desde Chrome en Android u ordenador.",
              "en": "In More → OBD reading you see live car data with a Bluetooth OBD adapter, from Chrome on Android or a computer.",
              "pt": "Em Mais → Leitura OBD vê dados do automóvel em direto com um adaptador OBD Bluetooth, no Chrome em Android ou computador."}},
    {"id": "2026-12-16-ampliar-mapa", "date": "2026-12-16",
     "title": {"es": "Mapa más grande", "en": "Bigger map", "pt": "Mapa maior"},
     "text": {"es": "En Cargadores cercanos y Gasolineras cercanas, el botón de la esquina pone el mapa y la lista a pantalla completa.",
              "en": "In Nearby chargers and Nearby petrol stations, the corner button shows the map and the list full screen.",
              "pt": "Em Carregadores próximos e Postos de combustível próximos, o botão do canto mostra o mapa e a lista em ecrã inteiro."}},
    {"id": "2026-12-15-motor-en-el-viaje", "date": "2026-12-15",
     "title": {"es": "El motor de gasolina en cada viaje", "en": "The petrol engine on each trip", "pt": "O motor a gasolina em cada viagem"},
     "text": {"es": "En Viajes → Ver trazado, la gráfica marca en naranja cuándo estuvo encendido el motor de gasolina.",
              "en": "In Trips → See route, the chart marks in orange when the petrol engine was running.",
              "pt": "Em Viagens → Ver percurso, o gráfico marca a laranja quando o motor a gasolina esteve ligado."}},
    {"id": "2026-12-15-avisarme", "date": "2026-12-15",
     "title": {"es": "Avisarme", "en": "Remind me", "pt": "Avisar-me"},
     "text": {"es": "En Inicio, bajo el mapa, desde cuándo está aparcado el coche y Avisarme, que te avisa pasado un rato. También en Carga.",
              "en": "On Home, under the map, see since when the car is parked and Remind me to be told after a while. Also on Charging.",
              "pt": "No Início, sob o mapa, desde quando o carro está estacionado e Avisar-me, que o avisa passado um tempo. Também em Carga."}},
    {"id": "2026-12-15-tu-mes", "date": "2026-12-15",
     "title": {"es": "Tu mes", "en": "Your month", "pt": "O seu mês"},
     "text": {"es": "En Estadísticas → Ver tu mes, el resumen de cada mes con gráficas y una imagen para compartir en la que eliges qué sale.",
              "en": "In Statistics → See your month, each month's summary with charts and a picture to share where you choose what shows.",
              "pt": "Em Estatísticas → Ver o seu mês, o resumo de cada mês com gráficos e uma imagem para partilhar em que escolhe o que sai."}},
    {"id": "2026-12-14-grafica-del-viaje", "date": "2026-12-14",
     "title": {"es": "Gráfica de cada viaje", "en": "A chart for each trip", "pt": "Gráfico de cada viagem"},
     "text": {"es": "En Viajes → Ver trazado tienes una gráfica de cómo fueron la batería, el depósito y la velocidad durante el viaje.",
              "en": "In Trips → See route, a chart shows how the battery, the tank and the speed went during the trip.",
              "pt": "Em Viagens → Ver percurso tem um gráfico de como foram a bateria, o depósito e a velocidade durante a viagem."}},
    {"id": "2026-12-09-financiacion", "date": "2026-12-09",
     "title": {"es": "Financiación del coche", "en": "Car finance", "pt": "Financiamento do carro"},
     "text": {"es": "Apunta tu préstamo en Coches → Compra y en Costes verás lo pagado, lo que queda y lo que ahorras al amortizar.",
              "en": "Enter your loan in Cars → Purchase and Costs shows what you have paid, what is left and what you save by repaying early.",
              "pt": "Registe o seu empréstimo em Carros → Compra e em Custos verá o que pagou, o que falta e o que poupa ao amortizar."}},
    {"id": "2026-12-08-plan-oficial-otras-marcas", "date": "2026-12-08",
     "title": {"es": "Plan oficial de Omoda, Jaecoo y Chery", "en": "Official plan for Omoda, Jaecoo and Chery",
               "pt": "Plano oficial da Omoda, Jaecoo e Chery"},
     "text": {"es": "Cada modelo trae el plan de mantenimiento de su manual, con lo que toca cambiar en cada revisión.",
              "en": "Each model comes with the maintenance plan from its manual, with what is replaced at each service.",
              "pt": "Cada modelo traz o plano de manutenção do seu manual, com o que se substitui em cada revisão."}},
    {"id": "2026-12-08-coches-electricos", "date": "2026-12-08",
     "title": {"es": "Coches eléctricos", "en": "Electric cars", "pt": "Carros elétricos"},
     "text": {"es": "Con un coche eléctrico desaparece todo lo de la gasolina: repostajes, depósito y consumos de combustible.",
              "en": "With an electric car everything about petrol goes away: refuels, the tank and fuel consumption.",
              "pt": "Com um carro elétrico desaparece tudo o que é da gasolina: abastecimentos, depósito e consumos de combustível."}},
    {"id": "2026-12-08-modelos-otras-marcas", "date": "2026-12-08",
     "title": {"es": "Modelos de Omoda, Jaecoo y Chery", "en": "Omoda, Jaecoo and Chery models", "pt": "Modelos Omoda, Jaecoo e Chery"},
     "text": {"es": "La ficha del coche trae sus modelos eléctricos y enchufables, con su batería, depósito y colores.",
              "en": "The car sheet lists their electric and plug-in models, with their battery, tank and paints.",
              "pt": "A ficha do carro traz os seus modelos elétricos e híbridos plug-in, com bateria, depósito e cores."}},
    {"id": "2026-12-08-confort-a-medida", "date": "2026-12-08",
     "title": {"es": "Confort a la medida de tu coche", "en": "Comfort that fits your car", "pt": "Conforto à medida do seu carro"},
     "text": {"es": "Solo salen los mandos que tiene tu coche, y la calefacción rápida enciende solo lo que lleva.",
              "en": "Only the controls your car has are shown, and quick heating switches on only what it has.",
              "pt": "Só aparecem os comandos que o seu carro tem, e o aquecimento rápido liga só o que ele tem."}},
    {"id": "2026-12-08-cuenta-del-coche", "date": "2026-12-08",
     "title": {"es": "Cuenta del coche", "en": "Car account", "pt": "Conta do carro"},
     "text": {"es": "Donde decía «cuenta de Ebro» ahora pone «cuenta del coche»: EVbro ya puede conectar coches de otras marcas.",
              "en": "Where it said “Ebro account” it now says “car account”: EVbro can now connect cars of other brands too.",
              "pt": "Onde dizia «conta Ebro» agora diz «conta do carro»: o EVbro já pode ligar carros de outras marcas."}},
    {"id": "2026-12-08-control-carga", "date": "2026-12-08",
     "title": {"es": "Control de carga más compacto", "en": "A more compact charging control",
               "pt": "Controlo de carregamento mais compacto"},
     "text": {"es": "Iniciar y Parar ocupan menos, y «Cómo funciona» explica con detalle qué hace cada uno.",
              "en": "Start and Stop take less room, and “How it works” explains in detail what each one does.",
              "pt": "Iniciar e Parar ocupam menos, e «Como funciona» explica em detalhe o que faz cada um."}},
    {"id": "2026-12-08-borrar-carga", "date": "2026-12-08",
     "title": {"es": "Borrar una carga", "en": "Delete a charge", "pt": "Apagar um carregamento"},
     "text": {"es": "Al desplegar una carga en el historial puedes borrarla, también las que registró el coche.",
              "en": "Unfolding a charge in the history lets you delete it, also those the car recorded.",
              "pt": "Ao abrir um carregamento no histórico pode apagá-lo, também os que o carro registou."}},
    {"id": "2026-12-07-electrico-combinado", "date": "2026-12-07",
     "title": {"es": "Consumo Eléctrico Combinado", "en": "Combined electric consumption", "pt": "Consumo Elétrico Combinado"},
     "text": {"es": "En Estadísticas y en Consumo, los kWh que cargas cada 100 km y lo que te cuesta la energía de esos km.",
              "en": "In Statistics and Consumption, the kWh you charge per 100 km and what the energy of those km costs you.",
              "pt": "Em Estatísticas e Consumo, os kWh que carrega a cada 100 km e o que lhe custa a energia desses km."}},
    {"id": "2026-12-07-gasolina-o-enchufe", "date": "2026-12-07",
     "title": {"es": "¿Gasolina o enchufe?", "en": "Petrol or plug?", "pt": "Gasolina ou tomada?"},
     "text": {"es": "En Energía, hasta qué precio del kWh te compensa cargar, y lo que te cuestan 100 km en cada sitio.",
              "en": "In Energy, up to what kWh price charging pays off, and what 100 km cost you in each place.",
              "pt": "Em Energia, até que preço do kWh compensa carregar, e o que lhe custam 100 km em cada sítio."}},
    {"id": "2026-12-07-casillas-gasolina", "date": "2026-12-07",
     "title": {"es": "Elige tus gasolinas", "en": "Choose your petrols", "pt": "Escolha as suas gasolinas"},
     "text": {"es": "En Gasolineras cercanas marca las gasolinas que quieres ver: 95 E5, 95 E10, Premium o 98.",
              "en": "In Nearby stations, tick the petrols you want to see: 95 E5, 95 E10, Premium or 98.",
              "pt": "Em Postos próximos, marque as gasolinas que quer ver: 95 E5, 95 E10, Premium ou 98."}},
    {"id": "2026-12-07-carga-rapida-cable", "date": "2026-12-07",
     "title": {"es": "Carga rápida", "en": "Fast charging", "pt": "Carregamento rápido"},
     "text": {"es": "Las cargas en un cargador rápido salen como carga: con su potencia, sus avisos y en el historial.",
              "en": "Charges at a fast charger show as charges: with their power, their notices and in the history.",
              "pt": "Os carregamentos num carregador rápido aparecem como carregamento: com a potência, os avisos e no histórico."}},
    {"id": "2026-12-07-historico-precios", "date": "2026-12-07",
     "title": {"es": "Histórico de precios", "en": "Price history", "pt": "Histórico de preços"},
     "text": {"es": "Bajo las gasolineras cercanas, cómo ha ido el precio en tu provincia y en tu gasolinera, día a día.",
              "en": "Under the nearby stations, how the price has moved in your province and at your station, day by day.",
              "pt": "Abaixo dos postos próximos, como o preço evoluiu no seu distrito e no seu posto, dia a dia."}},
    {"id": "2026-12-07-paises", "date": "2026-12-07",
     "title": {"es": "Gasolineras de Francia, Italia y Portugal", "en": "Stations in France, Italy and Portugal", "pt": "Postos de França, Itália e Portugal"},
     "text": {"es": "Gasolineras cercanas también enseña precios cuando viajas a Francia, Italia o Portugal.",
              "en": "Nearby stations also shows prices when you travel to France, Italy or Portugal.",
              "pt": "Postos próximos também mostra preços quando viaja para França, Itália ou Portugal."}},
    {"id": "2026-12-07-descuentos", "date": "2026-12-07",
     "title": {"es": "Mis descuentos", "en": "My discounts", "pt": "Os meus descontos"},
     "text": {"es": "Pon tus descuentos de Repsol, Cepsa y compañía, y las gasolineras salen con tu precio real.",
              "en": "Add your Repsol, Shell and other brand discounts, and the stations show your real price.",
              "pt": "Indique os seus descontos da Galp, Repsol e outras marcas, e os postos aparecem com o seu preço real."}},
    {"id": "2026-12-07-ultima-posicion", "date": "2026-12-07",
     "title": {"es": "Última posición conocida", "en": "Last known position", "pt": "Última posição conhecida"},
     "text": {"es": "Si una lectura llega sin posición, el mapa enseña la anterior y, si hace falta, te sugiere «Localizar coche».",
              "en": "If a read comes without a position, the map shows the previous one and, if needed, suggests «Locate car».",
              "pt": "Se uma leitura chegar sem posição, o mapa mostra a anterior e, se for preciso, sugere «Localizar carro»."}},
    {"id": "2026-12-06-aviso-carga", "date": "2026-12-06",
     "title": {"es": "Aviso de carga más discreto", "en": "A quieter charging notice", "pt": "Aviso de carregamento mais discreto"},
     "text": {"es": "La notificación de la carga lleva una barra fina en el texto y un círculo con el porcentaje.",
              "en": "The charging notification has a thin bar in its text and a ring with the percentage.",
              "pt": "A notificação do carregamento tem uma barra fina no texto e um círculo com a percentagem."}},
    {"id": "2026-12-06-consigna-inicio", "date": "2026-12-06",
     "title": {"es": "Consigna en Inicio", "en": "Target temperature on Home", "pt": "Temperatura definida no Início"},
     "text": {"es": "El widget de clima muestra la temperatura de consigna y la enciende a esa temperatura.",
              "en": "The climate widget shows the target temperature and turns the climate on at it.",
              "pt": "O widget do clima mostra a temperatura definida e liga o clima a essa temperatura."}},
    {"id": "2026-12-06-temperatura-interior", "date": "2026-12-06",
     "title": {"es": "Temperatura interior", "en": "Cabin temperature", "pt": "Temperatura interior"},
     "text": {"es": "En Confort, bajo la temperatura elegida, la que hay dentro del coche, si tu coche la envía.",
              "en": "In Comfort, under the chosen temperature, the one inside the car, if your car sends it.",
              "pt": "Em Conforto, abaixo da temperatura escolhida, a que está dentro do carro, se o seu carro a enviar."}},
    {"id": "2026-12-06-progreso-carga", "date": "2026-12-06",
     "title": {"es": "Progreso de la carga", "en": "Charging progress", "pt": "Progresso do carregamento"},
     "text": {"es": "Mientras carga, una notificación con una barra que se va rellenando, sin sonido.",
              "en": "While charging, a notification with a bar that fills up, without a sound.",
              "pt": "Durante o carregamento, uma notificação com uma barra que se vai enchendo, sem som."}},
    {"id": "2026-12-05-consumos-fiables", "date": "2026-12-05",
     "title": {"es": "Consumos más fieles", "en": "More faithful consumption figures", "pt": "Consumos mais fiéis"},
     "text": {"es": "Cada consumo sale de suficientes puntos de batería o de depósito, y con «≈» cuando es aproximado.",
              "en": "Each consumption figure comes from enough battery or tank points, with «≈» when it is approximate.",
              "pt": "Cada consumo resulta de pontos suficientes de bateria ou de depósito, com «≈» quando é aproximado."}},
    {"id": "2026-12-05-clima-grados", "date": "2026-12-05",
     "title": {"es": "Temperatura del clima", "en": "Climate temperature", "pt": "Temperatura do clima"},
     "text": {"es": "El deslizador va de grado en grado, como el coche, y el número es la temperatura que se envía.",
              "en": "The slider moves one degree at a time, like the car, and the number is the temperature that is sent.",
              "pt": "O cursor avança grau a grau, como o carro, e o número é a temperatura enviada."}},
    {"id": "2026-12-05-consumos", "date": "2026-12-05",
     "title": {"es": "Consumo EV, HEV y Combinado", "en": "EV, HEV and combined consumption", "pt": "Consumo EV, HEV e Combinado"},
     "text": {"es": "En Inicio, Viajes, Estadísticas y Repostajes: con el motor parado, con el motor en marcha y de todos los km.",
              "en": "On Home, Trips, Statistics and Fuel-ups: with the engine off, with the engine running and over all the km.",
              "pt": "No Início, Viagens, Estatísticas e Abastecimentos: com o motor desligado, com o motor em funcionamento e de todos os km."}},
    {"id": "2026-12-05-carga-rapida", "date": "2026-12-05",
     "title": {"es": "Carga rápida", "en": "Fast charging", "pt": "Carregamento rápido"},
     "text": {"es": "Mientras cargas en un cargador rápido, Parar e Iniciar salen apagados: el coche no admite programaciones.",
              "en": "While you charge at a fast charger, Stop and Start are greyed out: the car takes no schedules.",
              "pt": "Enquanto carrega num carregador rápido, Parar e Iniciar ficam desativados: o carro não aceita programações."}},
    {"id": "2026-12-05-repostajes", "date": "2026-12-05",
     "title": {"es": "Repostajes por periodo", "en": "Fuel-ups by period", "pt": "Abastecimentos por período"},
     "text": {"es": "El consumo se llama ahora «Consumo Combinado» y cada periodo cuenta solo los repostajes de esas fechas.",
              "en": "The consumption is now called «Combined consumption» and each period counts only the fuel-ups of those dates.",
              "pt": "O consumo chama-se agora «Consumo Combinado» e cada período conta só os abastecimentos dessas datas."}},
    {"id": "2026-12-04-parte", "date": "2026-12-04",
     "title": {"es": "Parte amistoso", "en": "Accident report", "pt": "Declaração amigável"},
     "text": {"es": "Haz el parte en el móvil: el otro conductor rellena sus datos con un QR y firmáis los dos en la pantalla.",
              "en": "Fill in the accident report on your phone: the other driver adds their details with a QR code and you both sign on the screen.",
              "pt": "Faça a declaração no telemóvel: o outro condutor preenche os seus dados com um QR e assinam os dois no ecrã."}},
    {"id": "2026-12-03-compartir", "date": "2026-12-03",
     "title": {"es": "Compartir la posición", "en": "Share the position", "pt": "Partilhar a posição"},
     "text": {"es": "Comparte la posición de tu coche durante un tiempo con quien tú quieras.",
              "en": "Share your car's position for a while with whoever you like.",
              "pt": "Partilhe a posição do seu carro durante algum tempo com quem quiser."}},
    {"id": "2026-12-03-bateria-hora", "date": "2026-12-03",
     "title": {"es": "Batería a una hora", "en": "Battery by a time", "pt": "Bateria a uma hora"},
     "text": {"es": "Di a qué hora sales y con cuánta batería, y EVbro programa la carga.",
              "en": "Say when you leave and with how much battery, and EVbro schedules the charge.",
              "pt": "Diga a que horas sai e com quanta bateria, e o EVbro programa o carregamento."}},
    {"id": "2026-12-03-tu-ano", "date": "2026-12-03",
     "title": {"es": "Tu año", "en": "Your year", "pt": "O seu ano"},
     "text": {"es": "El resumen de tu año con el coche, en Estadísticas, para verlo o compartirlo.",
              "en": "The summary of your year with the car, in Statistics, to look at or share.",
              "pt": "O resumo do seu ano com o carro, em Estatísticas, para ver ou partilhar."}},
    {"id": "2026-12-02-confort", "date": "2026-12-02",
     "title": {"es": "Confort programado", "en": "Scheduled comfort", "pt": "Conforto programado"},
     "text": {"es": "Programa también el volante, los asientos o «Calentar todo», no solo el clima.",
              "en": "Schedule the steering wheel, the seats or «Heat everything» too, not only the climate.",
              "pt": "Programe também o volante, os bancos ou «Aquecer tudo», não só o clima."}},
]


def _usable(entry: Any) -> bool:
    return (isinstance(entry, dict) and isinstance(entry.get("id"), str) and isinstance(entry.get("date"), str)
            and all(isinstance(entry.get(k), dict) and isinstance(entry[k].get("es"), str) and entry[k]["es"].strip()
                    for k in ("title", "text")))


def _in(entry: Dict[str, Any], lang: str) -> Dict[str, str]:
    """The entry in `lang` (Spanish where a translation is missing)."""
    return {"id": entry["id"], "date": entry["date"],
            "title": entry["title"].get(lang) or entry["title"]["es"], "text": entry["text"].get(lang) or entry["text"]["es"]}


async def for_user(session: AsyncSession, user: AppUser, lang: str | None = None) -> List[Dict[str, str]]:
    """Every entry this account may see, in its language, newest first."""
    lang = lang if lang in LANGUAGES else i18n.get_language()
    entries = [e for e in NEWS if _usable(e)]
    for ext in extensions.loaded():
        if not ext.news:
            continue
        try:
            if ext.news_visible is not None and not await ext.news_visible(session, user):
                continue
        except Exception:                                   # noqa: BLE001 — an extension's check never hides the app's own news
            _LOGGER.exception("News of the extension %s: its check failed and its entries are left out", ext.name)
            continue
        entries += [e for e in ext.news if _usable(e)]
    # by date only: the same day keeps the order of the list (a stable sort, also in reverse)
    return [_in(e, lang) for e in sorted(entries, key=lambda e: e["date"], reverse=True)]
