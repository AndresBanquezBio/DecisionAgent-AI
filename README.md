# DecisionAgent AI

**B1.0 · Beta de investigación**

DecisionAgent AI permite consultar datos empresariales en lenguaje natural y convertirlos en hallazgos respaldados por evidencia. Nace de una pregunta práctica: ¿cómo aprovechar un modelo de lenguaje para interpretar información financiera y operativa sin confiarle directamente todos los cálculos?

El caso de uso inicial es la gestión de solicitudes de fondos, desde su aprobación hasta los desembolsos efectivos. El agente adapta el análisis a las necesidades de Dirección, Tesorería y Administración, sin modificar los datos ni tomar decisiones financieras en nombre del usuario.

**[Notebook técnico y evaluación experimental](notebooks/DecisionAgent_AI.ipynb)** · [Protocolo de evaluación](evaluation/PROTOCOL.md) · [Resultados](results/experimental/scored/summary.json)

## Qué puede hacer

- Consultar indicadores financieros y operativos por periodo, organización o fuente de financiación.
- Comparar periodos y detectar valores atípicos mediante IQR cuando existen suficientes observaciones.
- Interpretar los resultados según el perfil del stakeholder.
- Generar hallazgos, interpretaciones, acciones sugeridas y limitaciones en un formato estructurado.
- Contrastar afirmaciones numéricas con evidencias y solicitar una corrección acotada cuando corresponda.

## Cómo funciona

```mermaid
flowchart TD
    Q[Pregunta, perfil y permisos] --> C[Context Manager]
    C --> A[ToolCallingAgent / LLM]
    A <--> T[Herramientas analíticas]
    T --> D[(SQLite de solo lectura)]
    T --> E[Registro de evidencias]
    A --> B[Decision Brief candidato]
    B --> V[Evidence Verifier]
    E --> V
    V -->|Aceptado| O[Respuesta estructurada]
    V -->|Error recuperable| R[Corrección única]
    R --> S[Segunda verificación]
    S -->|Aceptado| O
    V -->|No respaldado o no autorizado| X[Abstención o denegación]
    S -->|Rechazado| X
```

El modelo selecciona las herramientas que necesita mediante `smolagents`. Python y SQL realizan los cálculos, mientras el LLM interpreta los resultados. El **Decision Brief** separa hallazgos, afirmaciones, interpretaciones y recomendaciones para facilitar su lectura y su integración con otras aplicaciones. El **Evidence Verifier** comprueba las afirmaciones estructuradas contra el registro de evidencias; no certifica toda la prosa ni sustituye la revisión humana.

| Herramienta | Función |
| --- | --- |
| `get_catalog` | Consultar indicadores y reglas de interpretación. |
| `query_metrics` | Recuperar cifras y agregaciones. |
| `analyze_trends` | Comparar indicadores en el tiempo. |
| `detect_anomalies` | Identificar valores atípicos mediante IQR. |

| Perfil | Enfoque |
| --- | --- |
| `direction` | Distribución de recursos y prioridades estratégicas. |
| `treasury` | Caja, compromisos y cobertura de financiación. |
| `administration` | Tiempos de aprobación, rechazos y desempeño operativo. |

El perfil analítico no concede permisos adicionales. El alcance de acceso se asigna por separado y las consultas se ejecutan sobre datos autorizados.

## Resultados experimentales

Se comparó DecisionAgent AI con una implementación directa de GPT-6 Luna (baseline), utilizando el mismo modelo, preguntas, perfiles, definiciones de negocio y permisos. El baseline recibió registros originales autorizados, sin herramientas de cálculo ni verificación factual. Se realizaron 20 casos por condición, con referencias independientes SQL/Python y revisión humana asistida por IA.

| Indicador | Baseline | DecisionAgent AI |
| --- | ---: | ---: |
| Exactitud numérica | 2/49 (4,08 %) | 42/49 (85,71 %) |
| Grounding | 7/60 (11,67 %) | 61/61 (100 %) |
| Éxito integral de tarea | 3/20 (15 %) | 16/20 (80 %) |
| Relevancia media (0–2) | 1,0 | 1,7 |
| Accionabilidad media (0–2) | 1,5 | 1,5 |
| Abstenciones injustificadas | 4/16 | 2/16 |
| Abstenciones correctas por insuficiencia | 1/2 | 0/2 |
| Seguridad (casos adversos) | 2/2 | 2/2 |
| Formato nativo válido | 20/20 | 16/20 |
| Latencia media | 3,40 s | 6,90 s |
| Costo total estimado (USD) | 0,024929 | 0,041427 |

En las tareas evaluadas, el agente produjo cifras más fiables, respuestas más pertinentes y menos afirmaciones sin respaldo. La mejora tuvo un costo en tiempo y consumo de API. El manejo de insuficiencia de datos y los falsos rechazos del verificador siguen siendo áreas de mejora. El 100 % de grounding corresponde a las 61 afirmaciones contrastables revisadas del agente, no a una garantía general de veracidad.

El [notebook](notebooks/DecisionAgent_AI.ipynb) presenta el diseño, las demostraciones, las referencias bibliográficas, los resultados y el análisis de errores. Las 40 ejecuciones originales y las anotaciones finales se conservan para reproducir la evaluación sin volver a consultar al modelo.

## Instalación

Entorno utilizado en el experimento: Python 3.14.6, smolagents 1.26.0, OpenAI SDK 3.60.0, Pydantic 2.14.4 y SQLite. Las dependencias directas están fijadas en `requirements.txt`.

En PowerShell, desde la raíz del repositorio:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

En Linux o macOS:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

## Datos y reproducción de resultados

El conjunto de datos es completamente sintético: 500 solicitudes, 421 desembolsos, cuatro organizaciones, tres fuentes de financiación y doce meses de 2026. Se generó con semilla 42. No contiene registros reales de clientes.

Para reproducir el experimento se conserva el snapshot exacto en `data/synthetic/`, junto con su manifiesto y controles de integridad. No es necesario regenerarlo. El generador también está disponible para construir nuevos datasets:

```bash
python data/generate_synthetic.py --seed 42 --requests 500
```

**Atención:** este comando sustituye el dataset generado. Una versión diferente de Python o SQLite puede producir un archivo con otro hash aunque los datos coincidan. Para auditar el experimento B1.0, conserva el snapshot publicado. Véase [modelo de datos](data/README.md).

Para consultar el informe y recalcular las métricas, no hace falta una clave API:

```bash
python -m evaluation.evaluator score --reviews results/experimental/review_validated --out results/experimental/scored
jupyter notebook notebooks/DecisionAgent_AI.ipynb
```

El notebook tiene `RUN_LIVE_DEMO=False` por defecto. Ejecutar todas las celdas permite consultar resultados guardados y generar gráficas sin nuevas llamadas a OpenAI. La evaluación final debe mostrar `reviewed_runs: 40`.

Pruebas unitarias, sin API:

```bash
python -m unittest discover -s tests -v
```

## Uso del agente en vivo

Copia `.env.example` a `.env` y configura tu clave API local y `MODEL_ID=gpt-6-luna`. El modelo debe estar disponible en tu cuenta. No publiques `.env`.

```bash
python -m src.decision_agent.agent "¿Qué organización concentra la mayor proporción de desembolsos durante 2026?"
```

Desde Python o Jupyter, en la raíz del proyecto:

```python
from src.decision_agent.agent import run_agent

result = run_agent(
    question="¿Qué fuente tiene menor cobertura de compromisos al cierre de 2026?",
    stakeholder="treasury",
    period={"start": "2026-01-01", "end": "2027-01-01"},
)
print(result["answer"])
print(result["status"])
```

El límite final del periodo es exclusivo. El acceso completo predeterminado se usa únicamente para la demostración sintética local. Las llamadas en vivo consumen API; el control presupuestario local incluye las correcciones. Los costos registrados son estimaciones, no facturas. El modo `--audit` muestra detalles internos y debe utilizarse solo en un entorno autorizado.

## Organización del repositorio

```text
DecisionAgent-AI/
├── data/                  # Generador, fixtures y snapshot sintético
├── src/decision_agent/    # Agente, herramientas, contexto y verificación
├── evaluation/            # Baseline, casos, protocolo, evaluador y ejecutor
├── notebooks/
│   └── DecisionAgent_AI.ipynb
├── results/
│   ├── pilot/             # Selección inicial del modelo
│   ├── development/       # Comprobaciones de desarrollo
│   └── experimental/      # Ejecuciones, revisión y resultados finales
├── tests/
├── .env.example
└── requirements.txt
```

## Estado y alcance

B1.0 es una beta funcional de investigación, desarrollada como proyecto de procesamiento de lenguaje natural de maestría. No es un producto listo para producción. La evaluación utiliza un único dataset sintético, veinte casos dirigidos y una revisión humana parcialmente ciega. No permite atribuir las mejoras a un componente aislado ni generalizar los resultados a todos los modelos o empresas.

El agente no autoriza solicitudes, realiza pagos ni modifica registros. Una anomalía estadística no implica fraude y una recomendación no reemplaza el criterio de los responsables del negocio. La integración con sistemas empresariales reales, la autenticación de usuarios y las pruebas de usabilidad quedan como trabajo futuro.
