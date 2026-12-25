import os
import uvicorn

if __name__ == "__main__":
    uvicorn.run("nexa_qa.main:app",host="127.0.0.1",port=int(os.environ.get("NEXA_QA_PORT","8765")),workers=1)
