# How to ask questions about a repo

The resource locator can answer plain questions about any code repository, for example "How does the hybrid search work?" or "Where is the login handled?". An AI model reads the repo's files, answers your question, and tells you which files and lines it used, so you can check the answer yourself.

With `--rag`, the AI can also use Mini-RAG, which searches the repo by meaning instead of exact words. This helps most in big repos where file names don't tell you where things are.

---

## What happens when you ask

1. The program shows the AI your question and the list of top-level files.
2. The AI works in small steps, at most 15. Each step it does one thing:
   - lists a folder,
   - searches for a word,
   - reads up to 200 lines of a file, or
   - with `--rag`, asks Mini-RAG to find code by meaning.
3. It must read at least one file before it may answer, so it can't answer from memory.
4. It answers and lists its sources: the files and line numbers it used.

The AI can only read. It never changes anything in the repo, and it never reads secret files such as `.env`, keys or certificates.

---

## One-time setup

Do these steps once. You only need to repeat step 2 if you run `uv sync` again later.

**1. Open Terminal and go to the project folder.**

```bash
cd ~/Documents/GP/resource_locator
```

**2. Install the project and Mini-RAG.**

```bash
uv sync
uv pip install -e ../Mini-RAG
```

The first line installs the locator. The second connects Mini-RAG to it. `uv sync` removes Mini-RAG again, so whenever you run `uv sync`, run the second line after it.

**3. Add your AI key.**

Open the file `.env` in the `resource_locator` folder and put your NVIDIA key after the `=`:

```
NVIDIA_API_KEY=nvapi-your-key-here
```

No spaces and no quotes. Save the file. `.env` is never uploaded to GitHub, so your key stays private. Never paste the key in a chat or on the command line.

You can get a key at https://build.nvidia.com.

---

## Each time you want to ask about a repo

**4. Download the repo you want to ask about** (skip this if you already have it).

```bash
git clone https://github.com/omarbemo/Egyptian-Law-RAG ~/checkouts/Egyptian-Law-RAG
```

This puts a copy in the `~/checkouts` folder. Replace the link with any repo you want.

**5. Index it for Mini-RAG (recommended the first time).**

```bash
uv run python scripts/index_repo.py --repo ~/checkouts/Egyptian-Law-RAG
```

Mini-RAG reads the repo once and remembers what each part of the code is about. If you skip this step, the first question still works, but Mini-RAG may not be ready in time to help with it.

- A small repo takes a minute or two. About 50 MB of code takes 35 to 45 minutes.
- Next times are quick: only changed files are read again.
- The index is saved in `~/.cache/ai_service_locator/rag`, never inside your repo.
- The first time ever, Mini-RAG downloads its models (about 700 MB). After that they stay on your computer.

**6. Ask your question.**

```bash
uv run --with langchain-nvidia-ai-endpoints python scripts/ask.py \
  --repo ~/checkouts/Egyptian-Law-RAG --llm nvidia --rag \
  "How does the hybrid search combine the dense and sparse results?"
```

What each part means:

| Part | Meaning |
|------|---------|
| `--with langchain-nvidia-ai-endpoints` | adds the NVIDIA connector for this run |
| `--repo <folder>` | the repo to ask about |
| `--llm nvidia` | use NVIDIA's AI (the default model is Nemotron 3 Ultra) |
| `--rag` | let the AI use Mini-RAG. Remove it to ask without Mini-RAG |
| `"..."` | your question. Change it to anything you want |

---

## Reading the answer

The answer prints as JSON, like this (shortened):

```json
{
  "answer": "The hybrid search combines dense and sparse results using Reciprocal Rank Fusion (RRF) ...",
  "sources": [
    { "path": "src/rag_project/Hybird_Search.py", "start": 14, "end": 53 },
    { "path": "src/rag_project/Embedding_Dense.py", "start": 9, "end": 10 }
  ],
  "steps": 9
}
```

- `answer`: the AI's answer to your question.
- `sources`: the files and line ranges it used. Open them to check the answer.
- `steps`: how many steps the AI took, at most 15.

If the AI could not find an answer within 15 steps, `answer` says "I could not find an answer within the step limit." Try asking a more specific question.

---

## Good to know

- **Time:** each answer takes about 1 to 2 minutes, because NVIDIA's model takes around 15 seconds per step.
- **A harmless error at the end:** with `--rag` you may see a message that starts with `Exception ignored ... QdrantClient.__del__ ... ImportError: sys.meta_path is None`. The database complains while Python closes. The answer above it is complete.
- **Privacy:** the parts of the repo the AI reads are sent to NVIDIA to answer. That is fine for public repos. Think twice before using a private or company repo.
- **Without Mini-RAG:** remove `--rag`. The AI then finds files by listing folders and searching words only.
- **Other AI providers:** `--llm groq` uses Groq (needs `GROQ_API_KEY` in `.env` and `--with langchain-groq` instead of the NVIDIA connector). Groq's free account allows only 7,000 tokens per minute, which is too small for long files. See the README, section 2.
- **OpenRouter:** `--llm openrouter` uses OpenRouter (needs `OPENROUTER_API_KEY` in `.env` and `--with langchain-openai` instead of the NVIDIA connector). A free account allows only 50 requests a day, and a free service may keep what it is sent, so use only made-up code there. See the README, section 2.
- **Choosing an NVIDIA model:** add `--model <id>`. NVIDIA retires models often. `nvidia/nemotron-3-ultra-550b-a55b` and `z-ai/glm-5.3-flash` were tested and work. `mistralai/mistral-large-4-1t-a52b` does not.

---

## Example that was tested

- **Repo:** https://github.com/omarbemo/Egyptian-Law-RAG (31 files)
- **Question:** How does the hybrid search combine the dense and sparse results, and which embedding model is used for the dense vectors?
- **Answer:** Reciprocal Rank Fusion (RRF) through Qdrant's `FusionQuery`. Dense vectors come from `BAAI/bge-m3`. Sparse vectors come from SPLADE for English and BM25 for Arabic. Qdrant takes the top 20 from each, then merges them.
- **Checked:** every point matches the code in `Hybird_Search.py` and `Embedding_Dense.py`.
- **Run:** 9 steps, 73 seconds, with `--rag`.
