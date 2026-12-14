#!/usr/bin/env python3

import sys
import os
import re


DECISION_TEXT = (
    "EL LLM PIDE BUSCAR NUEVOS TERMINOS EN EL KNOWLEDGE GRAPH:"
)

STOP_TEXT = (
    "EL LLM RENUNCIA A PEDIR MAS TERMINOS DEL KNOWLEDGE BASE"
)


def read_goldtruth(filename):
    """
    Devuelve una lista de:
        (pregunta, [respuesta1, respuesta2, ...])

    Conserva el orden del fichero goldtruth.
    """
    entries = []
    current_question = None

    with open(filename, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\r\n")

            if line.startswith("<Q>"):
                current_question = line[3:].strip()

            elif line.startswith("<R>"):
                if current_question is None:
                    raise ValueError(
                        "Encontrado <R> sin un <Q> anterior"
                    )

                response_text = line[3:]

                if response_text.strip():
                    responses = [
                        x.strip()
                        for x in response_text.split(",")
                        if x.strip()
                    ]
                else:
                    responses = []

                entries.append((current_question, responses))
                current_question = None

    return entries


def read_reflexion(filename):
    """
    Devuelve un diccionario:

        pregunta -> {
            "elements": [elemento1, elemento2, ...],
            "events": [
                ("element", texto),
                ("decision", texto_despues_de_los_dos_puntos),
                ...
            ],
            "final_answer": texto de la respuesta final
        }

    'events' conserva el orden en el que aparecen Elements y decisiones,
    necesario para determinar qué información estaba disponible cuando
    el LLM decidió parar o continuar.

    'final_answer' contiene el texto comprendido entre la línea que
    comienza por "RESPUESTA FINAL" y la línea que comienza por
    "REFERENCIA CORRECTA".
    """

    with open(filename, "r", encoding="utf-8") as f:
        text = f.read()

    question_pattern = re.compile(
        r"^PREGUNTA:\s*(.*?)\s*$",
        re.MULTILINE
    )

    matches = list(question_pattern.finditer(text))
    questions = {}

    for i, match in enumerate(matches):
        question = match.group(1).strip()

        start = match.end()

        if i + 1 < len(matches):
            end = matches[i + 1].start()
        else:
            end = len(text)

        block = text[start:end]

        # ============================================================
        # Encontrar Elements y decisiones, conservando su posición
        # ============================================================

        event_matches = []

        element_pattern = re.compile(
            r"-+Beginning of Element-+\s*"
            r"(.*?)"
            r"-+End of Element-+",
            re.DOTALL
        )

        for element_match in element_pattern.finditer(block):
            element = element_match.group(1).strip()

            event_matches.append(
                (
                    element_match.start(),
                    "element",
                    element
                )
            )

        decision_pattern = re.compile(
            re.escape(DECISION_TEXT) + r"(.*)$",
            re.MULTILINE
        )

        for decision_match in decision_pattern.finditer(block):
            decision = decision_match.group(1).strip()

            event_matches.append(
                (
                    decision_match.start(),
                    "decision",
                    decision
                )
            )

        stop_pattern = re.compile(
            re.escape(STOP_TEXT)
        )

        for stop_match in stop_pattern.finditer(block):
            event_matches.append(
                (
                    stop_match.start(),
                    "decision",
                    "No"
                )
            )

        # Orden cronológico dentro del bloque.
        event_matches.sort(key=lambda x: x[0])

        events = [
            (event_type, content)
            for _, event_type, content in event_matches
        ]

        elements = [
            content
            for event_type, content in events
            if event_type == "element"
        ]

        # ============================================================
        # Extraer respuesta final
        # ============================================================

        final_answer_pattern = re.compile(
            r"^RESPUESTA FINAL.*?:\s*(.*?)"
            r"^REFERENCIA CORRECTA.*?:",
            re.MULTILINE | re.DOTALL
        )

        final_answer_match = final_answer_pattern.search(block)

        if final_answer_match:
            final_answer = final_answer_match.group(1).strip()
        else:
            final_answer = ""

        questions[question] = {
            "elements": elements,
            "events": events,
            "final_answer": final_answer,
        }

    return questions


def all_responses_found(responses, elements):
    """
    Devuelve True si TODOS los componentes de la referencia aparecen
    en alguno de los Elements disponibles.

    El matching es case-insensitive.
    """

    # Si la referencia está vacía, consideramos que está completa.
    if not responses:
        return True

    elements_lower = [
        element.lower()
        for element in elements
    ]

    responses_lower = [
        response.lower()
        for response in responses
    ]

    for response in responses_lower:
        if not any(
            response in element
            for element in elements_lower
        ):
            return False

    return True


def decision_is_stop(decision):
    """
    Una decisión es STOP si:
      - después de ':' no hay texto, o
      - aparece la palabra 'no', ignorando mayúsculas/minúsculas.
    """

    if not decision.strip():
        return True

    return re.search(
        r"\bno\b",
        decision,
        flags=re.IGNORECASE
    ) is not None


def calculate_metrics(goldtruth, reflexion):
    recalls = []
    precisions = []
    recalls_final = []

    stop_correcto = 0
    stop_incorrecto = 0
    loop_correcto = 0
    loop_incorrecto = 0

    reflexion_questions = {
        question.strip(): data
        for question, data in reflexion.items()
    }

    for question, responses in goldtruth:

        if question not in reflexion_questions:
            raise ValueError(
                f"No se ha encontrado la pregunta en reflexion.out.txt:\n"
                f"  {question}"
            )

        question_data = reflexion_questions[question]

        elements = question_data["elements"]
        events = question_data["events"]
        final_answer = question_data["final_answer"]

        # ============================================================
        # Recall / Precision
        # ============================================================

        elements_lower = [
            element.lower()
            for element in elements
        ]

        responses_lower = [
            response.lower()
            for response in responses
        ]

        # ------------------------------------------------------------
        # Recall_question
        # ------------------------------------------------------------

        if not responses:
            recall = 1.0

        else:
            found_responses = 0

            for response in responses_lower:
                if any(
                    response in element
                    for element in elements_lower
                ):
                    found_responses += 1

            recall = found_responses / len(responses)

        # ------------------------------------------------------------
        # Precision_question
        # ------------------------------------------------------------

        if not responses:
            if elements:
                precision = 0.0
            else:
                precision = 1.0

        elif not elements:
            # Regla original especificada:
            # R no vacía + ningún Element -> Precision = 1
            precision = 1.0

        else:
            correct_elements = 0

            for element in elements_lower:
                if any(
                    response in element
                    for response in responses_lower
                ):
                    correct_elements += 1

            precision = correct_elements / len(elements)

        recalls.append(recall)
        precisions.append(precision)

        # ============================================================
        # RecallFinal
        #
        # Porcentaje de componentes de la referencia que aparecen
        # en la respuesta final generada por el RAG.
        # ============================================================

        final_answer_lower = final_answer.lower()

        if not responses:
            recall_final = 1.0

        else:
            found_responses_final = 0

            for response in responses_lower:
                if response in final_answer_lower:
                    found_responses_final += 1

            recall_final = (
                found_responses_final / len(responses)
            )

        recalls_final.append(recall_final)

        # ============================================================
        # Análisis STOP / LOOP
        # ============================================================

        previous_elements = []

        decision_seen = False
        question_computed = False

        for event_type, content in events:

            if event_type == "element":
                previous_elements.append(content)
                continue

            if event_type != "decision":
                continue

            decision_seen = True

            # Si ya hemos clasificado la pregunta, ignoramos
            # decisiones posteriores.
            if question_computed:
                continue

            complete = all_responses_found(
                responses,
                previous_elements
            )

            if decision_is_stop(content):

                # El LLM decide parar.
                if complete:
                    stop_correcto += 1
                else:
                    stop_incorrecto += 1

                question_computed = True

            else:

                # El LLM pide otra iteración.
                if complete:
                    # Ya tenía toda la información:
                    # el loop era innecesario.
                    loop_incorrecto += 1
                    question_computed = True

                # Si NO estaba completa la información, el loop
                # es correcto, pero todavía no clasificamos la
                # pregunta: seguimos observando lo que ocurre.

        # Si hubo al menos una decisión de loop y nunca apareció
        # posteriormente una decisión clasificable como stop correcto,
        # stop incorrecto o loop incorrecto, clasificamos la pregunta
        # como loop correcto.
        #if decision_seen and not question_computed:
        #    loop_correcto += 1
        if not question_computed:
            if decision_seen:
                loop_correcto += 1
            else:
                raise ValueError(
                    "Pregunta sin ninguna decisión STOP/LOOP reconocida:\n"
                    f"  {question}"
                )

    if not recalls:
        raise ValueError(
            "El fichero goldtruth no contiene preguntas"
        )

    mean_recall = sum(recalls) / len(recalls)
    mean_precision = sum(precisions) / len(precisions)
    mean_recall_final = sum(recalls_final) / len(recalls_final)

    return (
        mean_recall,
        mean_precision,
        stop_correcto,
        stop_incorrecto,
        loop_correcto,
        loop_incorrecto,
        mean_recall_final,
    )


def main():
    if len(sys.argv) < 3:
        print(
            f"Uso: {sys.argv[0]} goldtruth directorio1 "
            f"[directorio2 ...]",
            file=sys.stderr
        )
        sys.exit(1)

    goldtruth_filename = sys.argv[1]
    directories = sys.argv[2:]

    try:
        goldtruth = read_goldtruth(goldtruth_filename)
    except (OSError, ValueError) as e:
        print(
            f"Error leyendo goldtruth: {e}",
            file=sys.stderr
        )
        sys.exit(1)

    for directory in directories:

        if not os.path.isdir(directory):
            print(
                f"Error: no existe el directorio {directory}",
                file=sys.stderr
            )
            continue

        execution_dirs = sorted(
            entry.path
            for entry in os.scandir(directory)
            if entry.is_dir()
            and entry.name.startswith("execution_")
        )

        if not execution_dirs:
            print(
                f"AVISO: no hay directorios execution_* "
                f"en {directory}",
                file=sys.stderr
            )
            continue

        for execution_dir in execution_dirs:

            execution_name = os.path.basename(
                execution_dir
            )

            reflexion_filename = os.path.join(
                execution_dir,
                "reflexion.out.txt"
            )

            try:
                reflexion = read_reflexion(
                    reflexion_filename
                )

                (
                    mean_recall,
                    mean_precision,
                    stop_correcto,
                    stop_incorrecto,
                    loop_correcto,
                    loop_incorrecto,
                    mean_recall_final,
                ) = calculate_metrics(
                    goldtruth,
                    reflexion
                )

                print(
                    f"{directory} "
                    f"{execution_name} "
                    f"{mean_recall:.6f} "
                    f"{mean_precision:.6f} "
                    f"{stop_correcto} "
                    f"{stop_incorrecto} "
                    f"{loop_correcto} "
                    f"{loop_incorrecto} "
                    f"{mean_recall_final:.6f}"
                )

            except (OSError, ValueError) as e:
                print(
                    f"Error procesando "
                    f"{directory}/{execution_name}: {e}",
                    file=sys.stderr
                )


if __name__ == "__main__":
    main()