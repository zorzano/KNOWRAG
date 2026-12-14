import logging
from RAGLLMTrace import configure_trace_logging
import os
import sys
import argparse
from openai import OpenAI
from RAGJudgeClient import request_judge_text
import random
import re


def first_digit(text):
    for char in text:
        if char.isdigit():
            return int(char)
    return 0  # Returns 0 if there are no digits
    
def rateAnswers(q, reference, context, a1):
                   
        question="Hemos hecho la siguiente pregunta a un sistema:\n"+\
                  "<COMIENZO DE PREGUNTA>\n"+\
                   q+"\n"+\
                   "<FIN DE PREGUNTA>\n"+\
                 " El sistema ha respondido lo siguiente:\n"+\
                 "<COMIENZO DE RESPUESTA 1>\n"+\
                 a1+"\n"+\
                 "<FIN DE RESPUESTA 1>\n"
        if ',' in reference:
            question+="Una respuesta correcta debe cualquiera de los términos nombrados en la siguiente información, a la que denominamos REFERENCIA:\n"+\
            "<COMIENZO DE REFERENCIA>\n"+\
            reference+"\n"+\
            "<FIN DE REFERENCIA>\n"
        else:
            question+="Una respuesta correcta debe contener al menos la siguiente información, a la que denominamos REFERENCIA:\n"+\
                "<COMIENZO DE REFERENCIA>\n"+\
                reference+"\n"+\
                "<FIN DE REFERENCIA>\n"
        
        question+="Para elaborar la respuesta el sistema ha empleado la siguiente información obtenida de un Grafo de Conocimiento, que denominamos CONTEXTO:\n"+\
                "<COMIENZO DE CONTEXTO>\n"+\
                context+"\n"+\
                "<FIN DE CONTEXTO>\n"
        
        question += "Valora la respuesta en 4 escalas distintas, con las referencias que te doy.\n"+\
            "a) Factual correctness ¿la respuesta es verdadera respecto al ground truth?\n"+\
            "   1: La respuesta no incluye ninguna información correcta, considerando la Referencia como fuente para verificar la corrección.\n"+\
            "   2: Una parte pequeña de la respuesta es correcta, considerando la Referencia como fuente para verificar la corrección.\n"+\
            "   3: Aproximadamente la mitad de la información de la respuesta es correcta, considerando la Referencia como fuente para verificar la corrección.\n"+\
            "   4: Casi toda la información de la respuesta es correcta, considerando la Referencia como fuente para verificar la corrección.\n"+\
            "   5: Toda la información de la respuesta es correcta, considerando la Referencia como fuente para verificar la corrección.\n"+\
            "\n"+\
            "b) Evidence completeness ¿incluye toda la información relevante necesaria para contestar la pregunta?\n"+\
            "   1: La respuesta no incluye ninguna información de la Referencia.\n"+\
            "   2: La respuesta incluye una pequeña parte de la Referencia.\n"+\
            "   3: La respuesta incluye buena parte de la información de la Referencia.\n"+\
            "   4: La respuesta incluye casi toda la información de la Referencia.\n"+\
            "   5: La respuesta incluye toda la información de la Referencia.\n"+\
            "\n"+\
            "c) Faithfulness ¿lo que dice está respaldado por la información contenida en el Contexto?\n"+\
            "   1: Nada de lo que se dice en la Respuesta está respaldado por el Contexto.\n"+\
            "   2: Una pequeña parte de lo que se incluye en la Respuesta está respaldada por el Contexto.\n"+\
            "   3: Aproximadamente la mitad de la información de la Respuesta está respaldada por el Contexto.\n"+\
            "   4: Casi toda la información de la Respuesta está respaldada por el Contexto.\n"+\
            "   5: Toda la información de la Respuesta está respaldada por el Contexto.\n"+\
            "\n"+\
            "d) Presentation quality ¿la respuesta está bien formulada, es clara, relevante, concisa, etc.?\n"+\
            "   1: Para un lector humano la Respuesta es ininteligible o presenta graves problemas de redacción o estructura que impiden comprenderla.\n"+\
            "   2: Para un lector humano la Respuesta es difícil de entender debido a problemas importantes de claridad, redacción, estructura o información irrelevante.\n"+\
            "   3: Para un lector humano la Respuesta es comprensible, pero presenta problemas apreciables de claridad, concisión, redacción o estructura.\n"+\
            "   4: Para un lector humano la Respuesta es clara y fácil de entender, aunque presenta pequeños problemas de concisión, redacción o estructura.\n"+\
            "   5: Para un lector humano la Respuesta es clara, concisa, precisa y bien estructurada, sin elementos innecesarios o confusos.\n"+\
            "\n"+\
            "Evalúa cada dimensión de forma independiente. Un defecto en una dimensión no debe reducir la puntuación de las demás salvo que afecte directamente al criterio evaluado. En particular, no penalices la calidad de presentación porque una afirmación sea factualmente incorrecta.\n"+\
            "\n"+\
            "Responde primero con una linea en la que hay 4 caracteres separados por espacios, uno por escala. [Factual correctness] [Evidence completeness] [Faithfulness] [Presentation quality]. Por ejemplo:\n"+\
            "3 4 4 3\n"+\
            "En la siguiente linea añade un breve texto explicando tu respuesta, que no incluya ninguna cifra. Si la pregunta se refiere a futbol, no tengas en cuenta datos que conozcas por tu cuenta posteriores al mundial de 2014. Si la respuesta contiene la respuesta pero traducida a español, valórala igual de bien."

        content = request_judge_text(client,
             model="openai/gpt-oss-20b",
             max_tokens=8192,
             temperature=0.1,
             top_p=0.9,
             extra_body={
                 "top_k": 40,
                 "provider": {
                     "only": ["amazon-bedrock"],
                     "allow_fallbacks": False,
                 },
             },
             response_format={ "type": "text" },
             messages=[
                {"role": "system", "content": "normal"},
                {"role": "user", "content": question}
             ])
 
        logger.info("ChatGPT Question:"+question)
        logger.info("ChatGPT Answer:"+content)
                
        first_line = content.strip().splitlines()[0]
        scores = [int(x) for x in first_line.split()]

        if len(scores) != 4 or any(x < 1 or x > 5 for x in scores):
            raise ValueError(f"Formato de puntuación incorrecto: {first_line}")

        return scores    


def read_questions_file(filename):
    answer_marker = (
        r"^RESPUESTA FINAL(?: GENERADA POR EL LLM|, NO GENERADA POR EL LLM):"
)
    """
    Lee un fichero de resultados y devuelve una lista con la estructura:

        [
            [pregunta, referencia, contexto, respuesta],
            [pregunta, referencia, contexto, respuesta],
            ...
        ]

    Los campos contexto, respuesta y referencia pueden ser multilínea.
    """

    with open(filename, "r", encoding="utf-8") as f:
        text = f.read()

    # Separar por las líneas de #######
    blocks = re.split(r"^#+\s*$", text, flags=re.MULTILINE)

    results = []

    for block in blocks:
        block = block.strip()

        if not block:
            continue

        # Pregunta
        match = re.search(
            r"^PREGUNTA:\s*(.*?)$",
            block,
            flags=re.MULTILINE
        )
        if not match:
            continue

        question = match.group(1).strip()

        # Contexto:
        # desde TERMINOS ENCONTRADOS... hasta RESPUESTA FINAL...
        # Contexto
        match = re.search(
            r"^TERMINOS ENCONTRADOS EN EL KNOWLEDGE GRAPH:\s*(.*?)"
            + answer_marker,
            block,
            flags=re.MULTILINE | re.DOTALL
        )

        context = match.group(1).strip() if match else ""


        # Respuesta
        match = re.search(
            answer_marker +
            r"\s*(.*?)"
            r"^REFERENCIA CORRECTA PARA LA RESPUESTA:",
            block,
            flags=re.MULTILINE | re.DOTALL
        )

        answer = match.group(1).strip() if match else ""

        # Referencia:
        # desde REFERENCIA CORRECTA... hasta el final del bloque
        match = re.search(
            r"^REFERENCIA CORRECTA PARA LA RESPUESTA:\s*(.*)$",
            block,
            flags=re.MULTILINE | re.DOTALL
        )

        reference = match.group(1).strip() if match else ""

        results.append([
            question,
            reference,
            context,
            answer
        ])

    return results   

logger = logging.getLogger(__name__)
configure_trace_logging('RAGCompareAnswers.log', 'DEBUG')
client = OpenAI(
    base_url="https://openrouter.ai/api/v1",
    api_key=os.environ.get("OPENROUTER_API_KEY"),
)
parser = argparse.ArgumentParser(
                    prog='RAG Rate one answers file, or compare two',
                    description='Rate one file with answers from KITI or compare two',
                    epilog='Knowledge and Things')
                    
parser.add_argument('-filename1', help="Text file 1 with questions, answers and optionally references")
parser.add_argument('-resultfile', help="Output file", default="rateresults4D.txt")


args=parser.parse_args()

qa1=read_questions_file(args.filename1)

nquestions=0
n = [[0] * 6 for _ in range(4)]

grades = []

for question, reference, context, answer1 in qa1:
    # TBD what happens if one answer is missing
    nquestions+=1
    res=rateAnswers(question, reference, context, answer1)
    print(res, end=" ", flush=True)
    for i in range(4):
        n[i][res[i]]+=1
    grades.append((question, res))
    
print("")
rf=open(args.resultfile, 'w', encoding='utf-8') 
rf.write("RAG Questions to KITI database rate executed. Results.\n")
rf.write("File 1:"+args.filename1+"\n")

# Print just line with grades

for q,g in grades:
    rf.write(str(g))
rf.write("\n")

# Print aggregates in file
total=[0.0] * 4
idFields=["FC","EC","FF","PQ"]
for i in range (4):
    rf.write(idFields[i]+":"+str(n[i][0])+","+str(n[i][1])+","+str(n[i][2])+","+str(n[i][3])+","+str(n[i][4])+","+str(n[i][5])+"\n")
    for j in range(6):
        total[i]+=j*n[i][j]
average = [x / nquestions for x in total]

rf.write("\n")
rf.write("Total questions counted:"+str(nquestions)+"\n")
rf.write("Average:"+str(average)+"\n")
print("Average:"+str(average)+"\n")

# Print detail grades in file
count=0
for q,g in grades:
    count+=1
    rf.write(str(count)+" Grade: "+str(g)+" Question: "+q+"\n")
rf.write("\n")

