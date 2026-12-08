# Cambios de S5000 Manager

## 1.28.1 — 2026-12-08
- Inspector: con un trozo seleccionado, el teclado MIDI toca solo la selección (en bucle mientras mantienes la tecla si «Reproducir con loop» está marcado); el Play de arriba sigue tocando el sample entero
- CHOP: los trozos suenan en las teclas blancas desde C3 (C3, D3, E3, F3…); la lista muestra la tecla de cada trozo
- La línea de reproducción ya no muestra tiempos negativos mientras arranca el sonido

## 1.28.0 — 2026-12-08
- Nuevo botón «🔊 Audio»: elegir sistema de audio (ASIO, WASAPI, DirectSound, MME) y tarjeta para escuchar con muy poco retardo; flujo siempre abierto, sin archivos temporales
- La línea de reproducción arranca teniendo en cuenta el retardo real de la tarjeta
- Windows 11: sin ahorro de energía (EcoQoS) y reloj de 1 ms respetado
- El instalador incluye sounddevice (con soporte ASIO); si falta, se puede instalar desde la ventana de audio

## 1.27.9 — 2026-12-08
- Windows 11: el programa pide que no se le aplique el ahorro de energía (EcoQoS) ni se ignore su reloj de 1 ms, para que la reproducción vaya fluida sin grabador de pantalla
- Si la línea de reproducción va por debajo de 40 actualizaciones/s, la consola lo indica junto al reloj de Windows

## 1.27.8 — 2026-12-08
- Windows: el programa pide al sistema temporizadores de 1 ms; la línea de reproducción, la pantalla remota y los avisos van fluidos sin necesidad de tener un grabador de pantalla abierto

## 1.27.7 — 2026-12-08
- Línea de reproducción más fluida (se actualiza cada 15 ms y se mueve en vez de redibujarse)
- Inspector: arrastrando sobre la onda se selecciona un trozo, que se puede reproducir una vez o en bucle (Espacio / Esc)
- Editor: con una selección y «Reproducir loop» marcado, la selección se repite en bucle
- El teclado del Inspector y del Editor ya no corta los samples largos a los 8 s

## 1.27.6 — 2026-12-08
- Escuchar WAV/AKP del disco ya no prueba la descarga directa, que dejaba el S5000 con «USB Write Timeout.» en pantalla; va siempre por la RAM
- El Explorador Akai también avisa antes de transferir un sample grande (transferir / dejarlo en el sampler / cancelar)
- Las unidades «No disk» ya no muestran errores del sampler

## 1.27.5 — 2026-12-07
- Programa AKP: al subir la nota baja por encima de la alta (o al revés) el keygroup se mueve entero en vez de ensancharse
- Programa AKP: la fila que editas ya no salta de sitio en la tabla y el editor sigue mostrando el mismo keygroup
- La rueda del ratón ya no cambia sin querer la nota o el sample de las listas desplegables
- Aviso en la barra de estado cuando dos keygroups se solapan

## 1.27.4 — 2026-12-07
- Programa AKP: nuevo botón «⊙ Tono original» (Mayús+clic = todos los keygroups) y mapeo «Frases / loops: una nota por sample a su tono original (desde C3)»
- Programa AKP: la casilla «Tecl.» (seguir el teclado) ahora se ve marcada en Windows
- Al tocar con el teclado un programa, las frases y loops largos suenan enteros (antes se cortaban a los 8 s) y a su tono original empiezan al instante

## 1.27.3 — 2026-12-06
- La línea «Cargando en RAM… puede tardar más de un minuto» parpadea en la consola mientras el Akai carga el sample
- Tras «Dejarlo en el sampler» o «Cargar en memoria», la pantalla del sampler se refresca sola (se pulsa la tecla de modo), sin tener que pulsar Sampler a mano

## 1.27.2 — 2026-12-06
- Preescucha de samples grandes desde el disco del Akai: si la transferencia al PC va a durar más de 10 s, se avisa con el tamaño y el tiempo estimados y se puede transferir y escuchar, dejarlo cargado en el sampler para escucharlo allí, o cancelar.

## 1.27.1 — 2026-12-06
- Previsualizar samples muy grandes (p. ej. 53 MB) desde el disco del Akai: se espera a que el S5000 termine de cargarlos en RAM (antes se cortaba a los 15 s y la conexión USB quedaba descolocada durante un rato).
- Si el sampler sigue ocupado con una orden larga, la siguiente orden espera a que termine; las respuestas atrasadas se descartan en vez de confundirse con otras (también en la pantalla remota).

## 1.27.0 — 2026-12-06
Primera versión de distribución con instalador (numeración 1.27.x: primera versión pública, basada en la v27 de desarrollo). Incluye:
- Pestañas SAMPLER (pantalla remota del S5000 con F1–F16, teclas de modo, rueda, texto directo con el teclado del PC, ratón sobre la pantalla) y ARCHIVOS (gestor PC ↔ Akai).
- Explorador Akai, inspector, editor de audio con loops y nota raíz, CHOP, creador de programas (AKP) y multis (AKM), imágenes ISO de S1000/S3000.
- Cargar en memoria desde el disco del Akai, dependencias, pausa/parada, reparación USB, trazas y caja negra.
- Teclado MIDI en programas, multis, inspector, editor y CHOP, con la línea de reproducción recorriendo la onda.
- Conversión automática a 16 bits al enviar al sampler.
- Interfaz y manual en español, inglés y francés.
- Ventana normal que recuerda tamaño y posición; barras de botones que se adaptan al ancho.
- Icono nuevo.
- Distribución en un solo ZIP: instalador, LÉEME en español (LEEME.txt), inglés (README_EN.txt) y francés (LISEZMOI_FR.txt) y versión portable.
