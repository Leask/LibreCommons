import nltk
import re


def init():
    nltk.download('punkt_tab')


def chunk(document, size=2048, overlap=1, join=True):
    chunks, maxLen = [], int(size / 3)
    sentences = nltk.sent_tokenize(document)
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


__all__ = [
    'init',
    'chunk',
]
