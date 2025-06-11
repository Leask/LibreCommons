from sentence_transformers import SentenceTransformer
import nltk
import re
import torch

# https://huggingface.co/Snowflake/snowflake-arctic-embed-m-v2.0
#MODEL = 'Snowflake/snowflake-arctic-embed-l-v2.0'
MODEL = 'Snowflake/snowflake-arctic-embed-m-v2.0'
#MODEL = '/data1/models/jina-embeddings-v3'
#MODEL = '/data1/models/Qwen3-Embedding-0.6B'
model, model_transformers, tokenizer_transformers, nltkReady = None, None, None, False


def init(model_id: str = ''):
    global nltkReady, model
    if not nltkReady:
        nltk.download('punkt_tab')
        nltkReady = True
    if not model:
        if model_id == "":
            model_id = MODEL
        model = SentenceTransformer(model_id, trust_remote_code=True)

def init_transformers():
    global nltkReady, model_transformers, tokenizer_transformers
    if not nltkReady:
        nltk.download('punkt_tab')
        nltkReady = True
    if not model_transformers:
        from transformers import AutoTokenizer, AutoModel
        from transformers.utils import is_flash_attn_2_available
        # for qwen3 embedding
        if is_flash_attn_2_available():
            model_transformers = AutoModel.from_pretrained(MODEL, trust_remote_code=True, attn_implementation="flash_attention_2", torch_dtype=torch.float16)
        else:
            model_transformers = AutoModel.from_pretrained(MODEL, trust_remote_code=True, torch_dtype=torch.float16)
        model_transformers = model_transformers.cuda()

        tokenizer_transformers = AutoTokenizer.from_pretrained(MODEL, padding_side='left')
        tokenizer_transformers.eod_id = tokenizer_transformers.convert_tokens_to_ids("<|endoftext|>")
        tokenizer_transformers.max_length = 8192

def chunk_by_sentence(document):
    init()
    return nltk.sent_tokenize(document)


def chunk(document, size=2048, overlap=1, join=True):
    chunks, maxLen = [], int(size / 3)
    sentences = chunk_by_sentence(document)
    for i in range(len(sentences)):
        subs = []
        if len(sentences[i]) > maxLen:
            for word in re.split(r'\s+', sentences[i]):
                if len(subs) and len(subs[-1]) + 1 + len(word) < maxLen:
                    subs[-1] += f' {word}'
                else:
                    subs.append(word)
        else:
            subs.append(sentences[i])
        for j in range(len(subs)):
            if len(chunks) and len(' '.join(chunks[-1])) + len(subs[j]) < size:
                chunks[-1].append(subs[j])
            else:
                chunks.append((
                    chunks[-1][-overlap:] if len(chunks) else []
                ) + [subs[j]])
    return [' '.join(chunk) for chunk in chunks] if join else chunks


def encode(chunks, query=False, mrl=0):
    init()
    resp = None
    if query:
        resp = model.encode(chunks, prompt_name='query', convert_to_tensor=True)
    else:
        resp = model.encode(chunks, convert_to_tensor=True)
    if mrl > 0:
        resp = resp[:, :mrl]
        resp = torch.nn.functional.normalize(resp, p=2, dim=1)
    resp = resp.tolist()
    assert len(resp) == len(chunks), f"Length mismatch: {len(resp)} != {len(chunks)}"
    return resp


def qwen3_tokenize(tokenizer, input_texts, eod_id, max_length):
    batch_dict = tokenizer(input_texts, padding=False, truncation=True, max_length=max_length-2)
    for seq, att in zip(batch_dict["input_ids"], batch_dict["attention_mask"]):
        seq.append(eod_id)
        att.append(1)
    batch_dict = tokenizer.pad(batch_dict, padding=True, return_tensors="pt")
    return batch_dict


def qwen3_last_token_pool(last_hidden_states: torch.Tensor, attention_mask: torch.Tensor) -> torch.Tensor:
    left_padding = (attention_mask[:, -1].sum() == attention_mask.shape[0])
    if left_padding:
        return last_hidden_states[:, -1]
    else:
        sequence_lengths = attention_mask.sum(dim=1) - 1
        batch_size = last_hidden_states.shape[0]
        return last_hidden_states[torch.arange(batch_size, device=last_hidden_states.device), sequence_lengths]


def encode_transformers(chunks, query=False, mrl=0):
    init_transformers()
    resp = None

    if query:
        query_chunks = []
        task = 'Given a web search query, retrieve relevant passages that answer the query'
        for chunk in chunks:
            prompt = f'Instruct: {task}\nQuery:{chunk}'
            query_chunks.append(prompt)
        chunks = query_chunks

    with torch.no_grad():
        batch_dict = qwen3_tokenize(tokenizer_transformers, chunks, tokenizer_transformers.eod_id, tokenizer_transformers.max_length)
        batch_dict.to(model_transformers.device)
        outputs = model_transformers(**batch_dict)
        embeddings = qwen3_last_token_pool(outputs.last_hidden_state, batch_dict['attention_mask'])
    resp = embeddings
    if mrl > 0:
        resp = resp[:, :mrl]
        resp = torch.nn.functional.normalize(resp, p=2, dim=1)
    assert len(resp) == len(chunks), f"Length mismatch: {len(resp)} != {len(chunks)}"
    resp = resp.tolist()
    return resp

def process(document, size=2048, overlap=1):
    try:
        chunks = chunk(document, size, overlap)
        embeddings = encode(chunks)
        result = []
        for i in range(len(chunks)):
            result.append({'chunk': chunks[i], 'embedding': embeddings[i]})
        return result
    except Exception as e:
        print(f'Error processing document: {e}')
        return None


if __name__ == '__main__':
    resp = process('Hello, world!')
    print(resp)

__all__ = [
    'init',
    'chunk',
    'chunk_by_sentence',
    'encode',
    'process',
]
