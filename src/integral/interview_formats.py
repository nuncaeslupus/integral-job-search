"""Step 12: drills for the interview formats that replaced the whiteboard.

A drill is offered, never imposed. `select` reads what the advert or the
recruiter said about the process and names the formats it mentions; when it
names none, the candidate is offered the choice instead of one being picked.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

LANGUAGES = ("en", "es", "ca")


@dataclass(frozen=True)
class Format:
    id: str
    #: Words that say this format in each language, matched on folded text.
    cues: dict[str, tuple[str, ...]]
    name: dict[str, str]
    drill: dict[str, str]


FORMATS: tuple[Format, ...] = (
    Format(
        "live_coding_with_ai",
        {
            "en": ("live coding", "pair programming", "ai assistant", "copilot"),
            "es": ("codigo en directo", "programacion en vivo", "asistente de ia", "copilot"),
            "ca": ("codi en directe", "programacio en directe", "assistent d'ia", "copilot"),
        },
        {
            "en": "Live coding with an AI assistant",
            "es": "Programación en vivo con un asistente de IA",
            "ca": "Programació en directe amb un assistent d'IA",
        },
        {
            "en": "Solve a small task out loud with an AI assistant. You are judged on how "
            "you direct it and how you check what it gives you: say what you ask and why, "
            "and test every answer before you accept it.",
            "es": "Resuelve una tarea pequeña en voz alta con un asistente de IA. Se valora "
            "cómo lo diriges y cómo compruebas lo que te da: di qué pides y por qué, y "
            "prueba cada respuesta antes de aceptarla.",
            "ca": "Resol una tasca petita en veu alta amb un assistent d'IA. Es valora com "
            "el dirigeixes i com comproves el que et dona: digues què demanes i per què, i "
            "prova cada resposta abans d'acceptar-la.",
        },
    ),
    Format(
        "review_ai_code",
        {
            "en": ("code review", "review code", "review ai", "review generated"),
            "es": ("revision de codigo", "revisar codigo", "revisar el codigo generado"),
            "ca": ("revisio de codi", "revisar codi", "revisar el codi generat"),
        },
        {
            "en": "Reviewing AI-generated code with planted bugs",
            "es": "Revisión de código generado por IA con errores plantados",
            "ca": "Revisió de codi generat per IA amb errors plantats",
        },
        {
            "en": "You are given code an AI wrote, with bugs planted in it. Read it as a "
            "reviewer: find each bug, say how you would prove it, and say what you would "
            "ask the author to change.",
            "es": "Te dan código escrito por una IA con errores plantados. Léelo como "
            "revisor: encuentra cada error, di cómo lo demostrarías y qué pedirías "
            "cambiar al autor.",
            "ca": "Et donen codi escrit per una IA amb errors plantats. Llegeix-lo com a "
            "revisor: troba cada error, digues com el demostraries i què demanaries "
            "canviar a l'autor.",
        },
    ),
    Format(
        "take_home_defended",
        {
            "en": ("take-home", "take home", "home assignment", "defend your"),
            "es": ("prueba para casa", "prueba tecnica en casa", "defender tu"),
            "ca": ("prova per a casa", "prova tecnica a casa", "defensar la teva"),
        },
        {
            "en": "A take-home done with AI, defended live",
            "es": "Una prueba para casa hecha con IA y defendida en directo",
            "ca": "Una prova per a casa feta amb IA i defensada en directe",
        },
        {
            "en": "Explain a piece of your own take-home as if the interviewer had never "
            "seen it: why each choice, what the AI wrote and what you changed, and what "
            "you would do with another day.",
            "es": "Explica una parte de tu propia prueba como si quien entrevista no la "
            "hubiera visto: por qué cada decisión, qué escribió la IA y qué cambiaste, y "
            "qué harías con un día más.",
            "ca": "Explica una part de la teva pròpia prova com si qui entrevista no "
            "l'hagués vista: per què cada decisió, què va escriure la IA i què vas "
            "canviar, i què faries amb un dia més.",
        },
    ),
    Format(
        "changing_requirements",
        {
            "en": ("system design", "requirements change", "changing requirements"),
            "es": ("diseno de sistemas", "cambian los requisitos", "requisitos cambiantes"),
            "ca": ("disseny de sistemes", "canvien els requisits", "requisits canviants"),
        },
        {
            "en": "A problem whose requirements change, or system design",
            "es": "Un problema cuyos requisitos cambian, o diseño de sistemas",
            "ca": "Un problema els requisits del qual canvien, o disseny de sistemes",
        },
        {
            "en": "Start a design from a first set of requirements, then take a change "
            "halfway: say what it breaks, what you keep, and what you would ask before "
            "redoing anything.",
            "es": "Empieza un diseño con un primer conjunto de requisitos y recibe un "
            "cambio a mitad: di qué rompe, qué conservas y qué preguntarías antes de "
            "rehacer nada.",
            "ca": "Comença un disseny amb un primer conjunt de requisits i rep un canvi a "
            "mitges: digues què trenca, què conserves i què preguntaries abans de refer "
            "res.",
        },
    ),
)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.casefold().replace("\u2019", "'"))
    return "".join(c for c in text if not unicodedata.combining(c))


def select(process: str) -> tuple[Format, ...]:
    """The formats a description of the process names, in any language.

    Empty when it names none: the caller then offers all four to choose from.
    """
    text = _fold(process)
    return tuple(
        f for f in FORMATS if any(cue in text for lang in LANGUAGES for cue in f.cues[lang])
    )


def drill(format_id: str, language: str) -> str:
    """The drill for one format, in `language`."""
    chosen = next(f for f in FORMATS if f.id == format_id)
    return chosen.drill[language]


def offer(process: str, language: str) -> list[str]:
    """What to put to the candidate: the named formats, or all four to choose from."""
    return [f.name[language] for f in select(process) or FORMATS]
