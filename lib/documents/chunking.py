import nltk
import re

nltkReady = False


def init():
    global nltkReady
    if not nltkReady:
        nltk.download('punkt_tab')
        nltkReady = True


def chunk_by_sentence(document):
    init()
    return nltk.sent_tokenize(document)


def chunk(document, size=1024, overlap=1, join=True):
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


if __name__ == "__main__":
    init()

    def generate_random_document(num_sentences=1000):
        document_sentences = []
        for i in range(num_sentences):
            document_sentences.append(f"Testing sentence {i+1:02d}.")
        return '\n'.join(document_sentences)
    doc = generate_random_document()
    result = chunk(doc)
    for i, r in enumerate(result):
        print(f"Chunk {i+1}:\n{r}\n")

__all__ = [
    'chunk',
    'chunk_by_sentence',
]
