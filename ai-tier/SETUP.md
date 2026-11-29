# AI inference tier setup

This tier is separate from the connected frontend/FastAPI mock stack. To test the web form, follow the [repository startup instructions](../README.md#run-the-frontend-and-api); Ollama is not needed. Starting this AI tier does not connect live generation or retrieval to `/api/ask`.

# **1. Download the Files from GITHUB**
This downloads the AI tier and the backend package containing its Python client.
```
# 1. Initialize Git inside your current empty folder
git init

# 2. Point it to your GitHub repository
git remote add origin https://github.com/EvanTostado/Unix-AI-Infrastucture-RAG-Deployment-Project.git

# 3. Turn on sparse-checkout and tell it WHICH subfolder you want
git sparse-checkout init --cone
git sparse-checkout set ai-tier backend

# 4. Pull the selected folders from GitHub
git pull origin main
```
You could also just download the whole project with
```
git clone https://github.com/EvanTostado/Unix-AI-Infrastucture-RAG-Deployment-Project.git
```

# **2. Spin up the Docker Container with Compose**
Run from the `ai-tier/` folder. The explicit project name is required by the replica hostnames in `nginx-ai.conf`:
```
docker compose -p ai-tier -f docker-compose.ai.yml up -d
```
-f will designate the docker compose file we are using
-d runs the containers in the background
This may take some time for the first time because it must download ~2gb worth of AI models

# **3. Interacting With the Containers**
First test that its running
```
sudo docker ps
```
There should be 3 containers running the load balancer and 2 ollama containers
Next test the standalone client (Python 3.11 or newer, from the repository root):
```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
python -m backend.ai_client
```

The client lives in `backend/ai_client.py` and runs a Python TypeError example with hand-supplied documentation. It reads `OLLAMA_BASE_URL` from the environment, defaulting to `http://127.0.0.1:11434` on the host. It does not call the web API. The web Compose backend joins the AI tier's `ai-tier_app_backend_net` network and sets `OLLAMA_BASE_URL=http://ai-lb:11434` for container-to-container access. Start this AI tier before the web stack; stop the web stack before taking this tier down.
The script has two main functions:
get_embedding(text)
 - will return the vector for a chunk to be used in the database
 - queries the embedding model
ask_rag_llm(request, retrieved_chunks)
 - takes an `AskRequest` from `backend.models` and a list of `RetrievedChunk` objects from `backend.ai_client` supplied by the caller
 - returns a validated `AskResponse` with four ordered `Section` objects, sources, and available metrics; retrieval is not implemented yet

## Stop the AI tier

From `ai-tier/`:

```bash
docker compose -p ai-tier -f docker-compose.ai.yml down
```

This stops the AI services independently of `docker-compose.web.yml`. The [web integration record](../docs/integration-checks.md) covers the mock path only; AI-tier runtime checks were not part of that verification.
