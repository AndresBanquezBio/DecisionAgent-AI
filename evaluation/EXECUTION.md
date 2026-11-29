# Ejecución experimental — exp-v1 (Fase IX)

El ejecutor `evaluation/run_experiment.py` usa el orden congelado `run_plan.json` (20 pares / 40 ejecuciones). A llama a `run_baseline(case)` una vez; B llama a `run_agent` con el mismo caso, perfil, periodo y scope; no utiliza las referencias como entrada del modelo. Ambas condiciones usan el ledger local existente `results/api_budget.sqlite`. Los resultados se guardan inmediatamente. No hay repetición automática por calidad ni reintentos de una solicitud incierta.

## 1. Preparación (PowerShell, raíz del repositorio, entorno virtual activo)

No ejecutar otros notebooks ni procesos que usen el ledger durante el experimento. Verificar que `.env` contiene el modelo `gpt-6-luna` y la clave local. No publicar la clave ni el ledger. No borrar reservas: el saldo local incluye solicitudes de uso incierto, no equivale al importe facturado por OpenAI.

```powershell
python -m evaluation.run_experiment preflight
```

El preflight no llama a la API. Muestra hashes distintos, cambios de finales de línea, dependencias, dataset, conteo de 20 proyecciones y presupuesto. Si falta el dataset o no coincide su SHA-256, detenerse e investigar (no cambiar la referencia ni regenerar a ciegas). El hash binario puede variar entre versiones de SQLite; si sucede, revisar equivalencia de registros y referencias por separado antes de decidir cómo proceder. No modificar `cases.json`, `references.json`, `run_plan.json`, protocolo ni evaluador.

La reserva preventiva de Luna es USD 0,263175 por solicitud, no su costo esperado. Se requiere espacio para una reserva en cada llamada; no se promete que 40 ejecuciones quepan. La reserva se liquida con tokens observados; ante uso incierto queda retenida. El límite acumulado sigue en USD 4; el de usuario USD 5 no se amplía. El presupuesto real debe verificarse también en el proveedor.

## 2. Congelación local

El último cambio de prompt del baseline y posibles cambios manuales de manejo de excepciones **no están en este paquete**. Revisar los archivos y diferencias de hashes antes de aprobar. Las diferencias CRLF/LF puras se registran y aceptan como equivalentes al snapshot, pero se congelan los bytes locales exactos. Solo se permiten diferencias revisadas en `evaluation/baseline.py`, `src/decision_agent/recovery.py`, `src/decision_agent/agent.py`, declaradas individualmente; cambios en otros componentes detienen el proceso. La prueba de SDK real de recuperación no se ha confirmado; si una excepción escapa del agente, el runner registra el fallo técnico, conserva el consumo del ledger y se detiene. No altera el agente ni agrega reintentos.

Si el único cambio revisado es el prompt del baseline y existen reservas antiguas:

```powershell
python -m evaluation.run_experiment freeze --accept-change evaluation/baseline.py --reason "Aclaracion de completitud antes de EXP; sin cambios de referencias" --ack-reserves
```

Si no hay cambios de contenido, omitir `--accept-change` y `--reason`. Si hay cambios revisados adicionales permitidos, incluir otro `--accept-change RUTA` y documentar todos en el motivo. `--ack-reserves` solo reconoce y conserva las reservas existentes; no las libera. Si no hay reservas, se puede omitir. La congelación vuelve a ejecutar la suite offline de `unittest`; si falla, no crea el manifiesto. Comprobar también que no haya pruebas esenciales omitidas en la salida. Registra commit disponible, estado dirty, versiones instaladas, hashes del código y dataset, versión de protocolo y huella del ledger. No modificar archivos congelados, dependencias ni ledger manualmente después de este paso. El manifiesto no se sobreescribe.

## 3. Ejecutar el lote (consume API)

```powershell
python -m evaluation.run_experiment run --live --limit 2
python -m evaluation.run_experiment status
python -m evaluation.run_experiment run --live
```

Las dos primeras ejecuciones son el primer par **real** del orden fijado (EXP-20 A y B), no un piloto descartable. `--limit 2` permite observar que se guardan los archivos; el segundo comando `run --live` continúa donde quedó. No repetir por respuestas desfavorables, JSON inválido, abstención o fallo de verificación. En caso de error técnico, reserva incierta o stop del guard, el lote guarda el resultado y se detiene; revisar el diagnóstico antes de continuar. El límite de lote cuenta ejecuciones, no solicitudes al modelo; B puede usar hasta seis. El guard impone presupuesto y tiempo por llamada. `status` no consume API.

### Interrupciones

El runner crea `intents/EXP-xx_A.json` antes de invocar la condición y luego escribe `runs/EXP-xx_A.json` atómicamente en el mismo filesystem. Un intento sin resultado queda incierto y bloquea reanudación; no se reenvía aunque no aparezca un cargo. Tras interrupción forzada, comprobar primero que el PID en `results/experimental/.runner.lock/owner.json` ya no está activo y que no hay otros procesos usando el ledger. Solo entonces retirar manualmente el directorio `.runner.lock` si quedó huérfano. Examinar ledger y archivos temporales. Si no se puede recuperar el resultado original, se puede registrar la interrupción como fallo técnico, sin repetirla:

```powershell
python -m evaluation.run_experiment seal-interrupted --confirm-stopped --reason "Proceso detenido; no se recupero respuesta original"
python -m evaluation.run_experiment status
```

El sellado requiere que el historial anterior del ledger permanezca intacto y que los nuevos registros correspondan como máximo a un run_id. La atribución presupone exclusividad de uso del ledger; no es una transacción distribuida con la API. Si existe actividad externa o dudas sobre uso, detenerse e investigar; no forzar una reanudación. Se preserva la diferencia entre no ejecutado, intento fallido e intento incierto. La latencia de un intento interrumpido no se inventa.

## 4. Preparar revisión (sin API)

Cuando los 40 resultados estén guardados, o si se decide cerrar explícitamente un lote parcial:

```powershell
python -m evaluation.evaluator prepare
```

Se generan `results/experimental/review/packets.json`, `numeric.csv`, `reviews.csv`, `facts.csv`. No volver a ejecutar prepare sobre anotaciones existentes. Seguir `evaluation/EVALUATION.md` para la revisión humana y usar `python -m evaluation.review_evidence ID_DE_REVIEW` cuando sea necesario. Posteriormente `python -m evaluation.evaluator score`. No puntuar candidatos internos rechazados ni confundir verificación interna con exactitud.

## 5. Archivos y privacidad

`local_freeze.json`, `intents/`, `runs/` y la revisión son registros del experimento. Revisar antes de publicar; contienen respuestas, trazas, evidencia sintética y metadatos de ejecución. No compartir `.env`, ledger, reservas individuales antiguas, logs privados, archivos temporales o `.runner.lock`. No cambiar respuestas guardadas. El notebook permanece offline por defecto y muestra progreso, no inicia el lote. No se han realizado llamadas experimentales al preparar este paquete.
