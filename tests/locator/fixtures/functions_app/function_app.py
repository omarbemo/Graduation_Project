import logging

import azure.functions as func

from helpers.storage import save_blob

app = func.FunctionApp()


@app.route(route="upload", methods=["POST"], auth_level=func.AuthLevel.FUNCTION)
def upload(req: func.HttpRequest) -> func.HttpResponse:
    name = req.params.get("name", "unnamed.bin")
    saved = save_blob(name, req.get_body())
    logging.info("Saved blob %s", saved)
    return func.HttpResponse(saved, status_code=201)


@app.timer_trigger(schedule="0 0 * * * *", arg_name="timer")
def cleanup(timer: func.TimerRequest) -> None:
    logging.info("Cleanup tick")
