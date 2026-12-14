import logging
import os
from pathlib import Path
from datetime import datetime
import sys
from GordopiloDialog import GordopiloDialog, GordopiloParameters
import argparse
import configparser
import time
from RAGLLMTrace import configure_trace_logging

GOLD_SOURCES = {
    "questions.txt": "questions.KITI.literal.2.txt",
    "questions.KITIliteral.txt": "questions.KITI.literal.2.txt",
    "questionsIRN.txt": "questionsIRN.2.txt",
}


def parse_question_answer_file(file_path):
    fields = {}
    section = None
    with open(file_path, encoding="utf-8") as stream:
        for line in stream:
            line = line.rstrip()
            if line.startswith(("<Q>", "<R>", "<G>")):
                section = line[:3]
                if section == "<Q>":
                    if "<R>" in fields:
                        yield question_record(fields)
                    fields = {}
                if section == "<Q>" or "<Q>" in fields:
                    fields[section] = [line[3:]]
            elif section in fields:
                fields[section].append(line)
    if "<R>" in fields:
        yield question_record(fields)


def question_record(fields):
    question = "\n".join(fields["<Q>"]).strip()
    reference = "\n".join(fields["<R>"]).strip()
    gold = "\n".join(fields["<G>"]).strip() if "<G>" in fields else None
    return question, reference, gold


def load_companion_gold(questionfile):
    path = Path(questionfile)
    name = GOLD_SOURCES.get(path.name)
    if name is None:
        return {}
    source = path.with_name(name)
    if not source.is_file():
        return {}
    return {
        question: gold
        for question, _, gold in parse_question_answer_file(source)
        if gold is not None
    }


logger = logging.getLogger(__name__)

parser = argparse.ArgumentParser(
                    prog='RAG Ask Questions',
                    description='Ask questions from file to KITI base',
                    epilog='Knowledge and Things')
                    
parser.add_argument('-filename', help="Text file with configuration", default="config.txt")
parser.add_argument('-question', help="Single question to execute (instead of question file)", default=None)


parser.add_argument('-logfile', help="Log file path",
                    default=f"RAGAskQuestions.{datetime.now():%M%S}.{os.getpid()}.log")
parser.add_argument('-loglevel', choices=['TRACE', 'DEBUG', 'INFO', 'WARNING', 'ERROR'],
                    default='INFO', help='Application log level (default: INFO)')
args=parser.parse_args()
configure_trace_logging(args.logfile, args.loglevel)
config = configparser.ConfigParser()
with open(args.filename) as config_file:
    config.read_file(config_file)
questionfile = config.get('CONFIG', 'QuestionsFile')
outputfile = config.get('CONFIG', 'OutputFile')

def optional_config(name):
    """Treat omitted, empty and explicit None options as unset."""
    value = config.get('CONFIG', name, fallback=None)
    if value is None or not value.strip() or value.strip().lower() == 'none':
        return None
    return value.strip()


#Analysis of parameters
method = config.get('CONFIG', 'method', fallback='knowrag').strip().lower()
if method not in ('knowrag', 'kaping', 'structgpt'):
    raise ValueError(f"Unknown method: {method}")
entity_linker = config.get('CONFIG', 'entityLinker', fallback='embedding').strip().lower()
n_hits = config.getint('CONFIG', 'nHitsKG', fallback=10 if method == 'kaping' else 1)
n_terms = config.getint('CONFIG', 'extractTerms', fallback=0)
if method in ('kaping', 'structgpt'):
    if entity_linker not in ('embedding', 'literal') or n_hits < 1 or n_terms < 0:
        raise ValueError(f'{method} requires entityLinker=embedding|literal, nHitsKG>=1, extractTerms>=0')
    if method == 'structgpt':
        if config.getint('CONFIG', 'extractLoopTerms', fallback=0) < 0 or config.getint('CONFIG', 'nLoopsExtra', fallback=0) < 0:
            raise ValueError('StructGPT requires nonnegative continuation limits')
        from StructGPTDialog import StructGPTDialog
        dialog_type = StructGPTDialog
    else:
        from KapingDialog import KapingDialog
        dialog_type = KapingDialog
else:
    dialog_type = GordopiloDialog
gpp=GordopiloParameters()
gpp.LLMModel=config.get('CONFIG', 'LLMModel', fallback=None)
gpp.DModuleAnswer=config.get('CONFIG', 'DModuleAnswer', fallback="naturallanguage")
gpp.base_url = optional_config('base_url')
order = optional_config('order')
# Provider names are listed in priority order, separated by commas.
gpp.order = [provider.strip() for provider in order.split(',') if provider.strip()] if order is not None else None
allow_fallbacks = optional_config('allow_fallbacks')
gpp.allow_fallbacks = config.getboolean('CONFIG', 'allow_fallbacks') if allow_fallbacks is not None else None
enable_thinking = optional_config('enable_thinking')
gpp.enable_thinking = config.getboolean('CONFIG', 'enable_thinking') if enable_thinking is not None else None
temperature = optional_config('temperature')
gpp.temperature = float(temperature) if temperature is not None else None
max_tokens = optional_config('max_tokens')
gpp.max_tokens = int(max_tokens) if max_tokens is not None else None
top_p = optional_config('top_p')
gpp.top_p = float(top_p) if top_p is not None else None
top_k = optional_config('top_k')
gpp.top_k = int(top_k) if top_k is not None else None
gpp.KG=bool(config.get('CONFIG', 'KG', fallback="No") == "Yes")
gpp.nHitsKG=n_hits
gpp.entityLinker=entity_linker
gpp.expandQuestion=int(config.get('CONFIG', 'expandQuestion', fallback="0"))
gpp.askIsQuestion=bool(config.get('CONFIG', 'askIsQuestion', fallback="No") == "Yes")
gpp.extractTerms=n_terms
gpp.extractLoopTerms=int(config.get('CONFIG', 'extractLoopTerms', fallback="0"))
gpp.nLoopsExtra=int(config.get('CONFIG', 'nLoopsExtra', fallback="0"))
if (gpp.LLMModel == "None" or gpp.LLMModel == "none"):
    gpp.LLMModel=None

print("Questions File:"+questionfile)
print("Output File:"+outputfile)

gp=dialog_type()

try:
    with open(outputfile, 'w', encoding='utf-8') as of:
        gpp.of=of

        gp.setParameters(gpp)


        # If command line test
        if args.question is not None:
            print ("Question:"+args.question+"\n")
            print ("Answer:"+gp.answerText(args.question)+"\n")
            print ("ReflexionTrace:\n"+gp.getReflexionTrace())
        else:
            pairs = list(parse_question_answer_file(questionfile))
            companion_gold = load_companion_gold(questionfile)
            positiveResults=0
            # Print the question-answer pairs
            for question_index, (question, reference, gold) in enumerate(pairs, 1):
                logger.info("Question:\n"+question+"\n")
                of.write("<Q>\n"+question+"\n")
                logger.info("Reference:\n"+reference+"\n")
                of.write("<R>\n"+reference+"\n")
                if gold is None:
                    gold = companion_gold.get(question)
                if gold is not None:
                    of.write(f"<G>\n{gold}\n")
                question_started = time.perf_counter()
                try:
                    gpanswer=gp.answerText(question)
                except Exception as exc:
                    # Keep a complete record and preserve positional QA alignment.
                    # Interrupts and output/serialization failures still abort the run.
                    logger.exception("Question %s failed; recording ERROR and continuing",
                                     question_index)
                    gpanswer = "ERROR"
                    gp.reflexionTrace += "\nERROR: " + type(exc).__name__ + " (see log)\n"
                question_seconds = time.perf_counter() - question_started
                logger.info("Gordopilo Answer:\n"+gpanswer+"\n")
                of.write("<A>\n"+gpanswer+"\n")
                of.write(gp.questionTokenUsage.to_block(question_seconds))
                of.write("<H>\n"+gp.getReflexionTrace()+"\n")
                of.flush()
                logger.info("-" * 40)
        
                print(".", end="", flush=True)
            print("")
finally:
    gp.close()
