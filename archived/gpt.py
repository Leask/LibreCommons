from openai import OpenAI
import os
import requests

GPT_MODEL_NAME = os.getenv('GPT_MODEL') or 'gpt-5'
OLLAMA_MODEL_NAME = os.getenv('OLLAMA_MODEL') or 'gemma3:12b-it-qat'
GPT_API_KEY = os.getenv('GPT_API_KEY') or ''
OLLAMA_API_BASE = (
    f"{os.getenv('OLLAMA_API_BASE') or 'http://localhost:11434'}/v1"
)

gpt_client = None
ollama_client = None


def generate(prompt, json=False, model=GPT_MODEL_NAME, api_key=None,
             api_base=None):
    global gpt_client
    if not gpt_client:
        gpt_client = OpenAI(
            api_key=api_key,
            base_url=api_base,
        )
    response_format = {'type': 'json_object'} if json else None
    response = gpt_client.chat.completions.create(
        model=model,
        messages=[{'role': 'user', 'content': prompt}],
        response_format=response_format,
    )
    return response.choices[0].message.content


def generate_by_ollama(
    messages, json=False, model=OLLAMA_MODEL_NAME, api_base=OLLAMA_API_BASE
):
    global ollama_client
    if not ollama_client:
        ollama_client = OpenAI(
            api_key=None,
            base_url=api_base,
        )
    if isinstance(messages, str):
        messages = [{'role': 'user', 'content': messages}]
    response_format = {'type': 'json_object'} if json else None
    try:
        response = ollama_client.chat.completions.create(
            model=model,
            messages=messages,
            response_format=response_format,
        )
        return response.choices[0].message.content.replace(
            '<start_of_turn>', ''
        ).replace(
            '<end_of_turn>', ''
        ).replace(
            '</start_of_turn>', ''
        ).replace(
            '</end_of_turn>', ''
        ).strip()
    except Exception as e:
        print(f'Ollama API error: {e}')
        print(f'Make sure Ollama is running at {api_base}')
        raise e


__all__ = [
    'generate',
    'generate_by_ollama',
]
