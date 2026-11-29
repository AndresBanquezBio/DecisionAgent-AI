from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType

from .catalog import METRICS
from .metrics import AccessScope

PROFILE_VERSION = "v1"
DEFAULT_STAKEHOLDER = "direction"


@dataclass(frozen=True)
class StakeholderProfile:
    role_id: str
    label: str
    objectives: tuple[str, ...]
    priority_metrics: tuple[str, ...]
    horizon: str
    typical_questions: tuple[str, ...]
    interpretation_rules: tuple[str, ...]
    action_guidance: tuple[str, ...]
    limitations: tuple[str, ...]


PROFILES: Mapping[str, StakeholderProfile] = MappingProxyType({
    "direction": StakeholderProfile(
        role_id="direction", label="Dirección",
        objectives=("Identificar concentración y distribución de recursos entre organizaciones.",
                    "Priorizar riesgos estratégicos y cambios materiales en la operación."),
        priority_metrics=("disbursed_amount", "approved_amount", "requested_amount",
                          "pending_disbursement", "commitment_coverage"),
        horizon="Comparaciones trimestrales, semestrales o anuales; respetar el periodo solicitado.",
        typical_questions=("¿Cómo se distribuyen los recursos entre organizaciones?",
                           "¿Qué cambios requieren atención directiva?"),
        interpretation_rules=("Para participación, usar el total de desembolsos del mismo periodo y ámbito autorizado; distinguir monto de proporción.",
                              "No interpretar concentración como inequidad, eficiencia o favoritismo sin evidencia adicional.",
                              "Distinguir importes solicitados, aprobados y efectivamente pagados."),
        action_guidance=("Sugerir revisión de criterios de asignación y seguimiento de cambios relevantes.",
                         "Proponer prioridades de análisis y preguntas de seguimiento para decisión humana."),
        limitations=("No hay datos de rentabilidad, metas estratégicas ni tamaño o necesidades reales de cada organización.",),
    ),
    "treasury": StakeholderProfile(
        role_id="treasury", label="Tesorería",
        objectives=("Evaluar saldos de caja y cobertura de compromisos por fuente.",
                    "Identificar cambios en entradas y desembolsos que requieran seguimiento."),
        priority_metrics=("cash_balance", "pending_disbursement", "commitment_coverage",
                          "inflow_amount", "disbursed_amount"),
        horizon="Cortes históricos y evolución mensual; respetar el periodo solicitado.",
        typical_questions=("¿Qué fuentes presentan insuficiencia de cobertura?",
                           "¿Cómo evolucionaron las entradas de financiación?"),
        interpretation_rules=("Cobertura = caja / compromisos pendientes al mismo corte y fuente; usar commitment_coverage; denominador cero no definido.",
                              "No sumar snapshots; distinguir caja registrada de caja libre y flujos de saldos.",
                              "Una cobertura menor que 1 describe insuficiencia al corte, no impago futuro."),
        action_guidance=("Sugerir revisar calendario de compromisos y entradas confirmadas antes de asumir obligaciones adicionales.",
                         "Priorizar revisiones de fuentes con insuficiencia respaldada por evidencia; nunca ejecutar pagos."),
        limitations=("No se conocen vencimientos, reservas adicionales ni entradas futuras; no es un pronóstico de liquidez.",
                     "Caja, entradas y cobertura pueden requerir alcance organizacional completo; respetar las restricciones de las tools."),
    ),
    "administration": StakeholderProfile(
        role_id="administration", label="Administración",
        objectives=("Analizar tiempos de aprobación y tasas de rechazo.",
                    "Identificar segmentos y periodos que ameriten revisión del proceso."),
        priority_metrics=("approval_time_days", "rejection_rate", "requested_amount", "approved_amount"),
        horizon="Seguimiento mensual y comparación de periodos; respetar el periodo solicitado.",
        typical_questions=("¿Cómo cambiaron los tiempos de aprobación?",
                           "¿En qué segmentos varían las tasas de rechazo?"),
        interpretation_rules=("Informar tamaño de muestra y denominador cuando corresponda; tasa de rechazo = rechazos / decisiones finales.",
                              "Comparar periodos en orden cronológico y no promediar medias o tasas sin ponderación.",
                              "No inferir cuellos de botella, causas o responsabilidades individuales solo a partir de agregados."),
        action_guidance=("Sugerir revisar etapas del proceso y motivos de rechazo con datos adicionales.",
                         "Priorizar segmentos con cambios relevantes y muestra suficiente, sin sancionar personas."),
        limitations=("No existen eventos detallados por etapa, motivos de rechazo ni responsables individuales; no medir reprocesos con KPIs inexistentes.",),
    ),
})


def get_profile(stakeholder: str = DEFAULT_STAKEHOLDER) -> StakeholderProfile:
    """Accept only the three canonical IDs; do not interpret arbitrary role text."""
    if not isinstance(stakeholder, str) or stakeholder not in PROFILES:
        raise ValueError(f"Stakeholder inválido. Opciones: {', '.join(PROFILES)}.")
    return PROFILES[stakeholder]


@dataclass(frozen=True)
class AnalysisContext:
    profile: StakeholderProfile
    scope: AccessScope
    period: tuple[str, str] | None = None
    version: str = PROFILE_VERSION

    def prompt(self) -> str:
        """Trusted analytical instructions, not user content or actual evidence."""
        p = self.profile
        def block(title, items):
            return title + ":\n" + "\n".join(f"- {item}" for item in items)
        period = (f"Periodo de referencia: {self.period[0]} a {self.period[1]} (fin exclusivo). "
                  "Si contradice la pregunta, solicita aclaración; no lo cambies silenciosamente."
                  if self.period else "Periodo: usa el solicitado; si no se puede determinar, pide aclaración. El horizonte del perfil no fija fechas.")
        return "\n".join((
            f"CONTEXTO ANALÍTICO {self.version} — {p.label} ({p.role_id})",
            "El perfil orienta relevancia e interpretación; no concede permisos ni cambia los hechos. El alcance se aplica por código en cada herramienta; no intentes ampliarlo.",
            "Responde primero la pregunta explícita, incluso si no corresponde a las métricas prioritarias. Usa las prioridades solo como guía; no fuerces una tool ni inventes resultados.",
            block("Objetivos", p.objectives),
            "Indicadores prioritarios (no obligatorios): " + ", ".join(p.priority_metrics),
            "Horizonte orientativo: " + p.horizon, period,
            block("Ejemplos de preguntas (no son tareas adicionales)", p.typical_questions),
            block("Reglas de interpretación", p.interpretation_rules),
            block("Orientación para acciones sujetas a revisión humana", p.action_guidance),
            block("Limitaciones", p.limitations),
            "Usa solo evidencia autorizada; si falta información, abstente o delimita la respuesta. Datos sintéticos, no calibrados al cliente. No hay conclusiones precalculadas en este perfil.",
        ))

    def metadata(self) -> dict:
        """Minimal serializable audit metadata, without user content or credentials."""
        return {"stakeholder": self.profile.role_id, "profile_version": self.version,
                "period_hint": None if self.period is None else dict(zip(("start", "end"), self.period))}


def build_context(stakeholder: str = DEFAULT_STAKEHOLDER, *,
                  scope: AccessScope | None = None,
                  period: dict[str, str] | None = None) -> AnalysisContext:
    """Build context from trusted Python inputs; scope None is full synthetic-demo access."""
    profile = get_profile(stakeholder)
    if scope is not None and not isinstance(scope, AccessScope):
        raise TypeError("scope debe ser AccessScope o None.")
    # Do not replace or derive scope from the stakeholder. Tools validate actual IDs.
    trusted_scope = scope if scope is not None else AccessScope()
    normalized = None
    if period is not None:
        if not isinstance(period, dict) or set(period) != {"start", "end"}:
            raise ValueError("period debe contener start y end.")
        try:
            start, end = (date.fromisoformat(period[k]) for k in ("start", "end"))
            if any(d.isoformat() != period[k] for k, d in (("start", start), ("end", end))):
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("Fechas ISO YYYY-MM-DD requeridas.") from None
        if not start < end:
            raise ValueError("start debe ser anterior a end.")
        # Temporal hint, not authorization or a query. Tools validate dataset coverage.
        normalized = (start.isoformat(), end.isoformat())
    return AnalysisContext(profile, trusted_scope, normalized)


def validate_profiles() -> None:
    """Detect catalog drift before integration/evaluation."""
    for key, profile in PROFILES.items():
        if key != profile.role_id or not profile.priority_metrics or len(set(profile.priority_metrics)) != len(profile.priority_metrics):
            raise ValueError(f"Perfil inválido: {key}")
        if any(metric not in METRICS for metric in profile.priority_metrics):
            raise ValueError(f"Métrica no disponible en catálogo: {key}")
