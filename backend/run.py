import os

import uvicorn

# Совпадайте с NEXT_PUBLIC_API_BASE на фронте (например PORT=8089 и API http://127.0.0.1:8089/api/v1).
if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8088"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=True)

