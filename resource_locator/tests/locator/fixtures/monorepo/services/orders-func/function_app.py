# orders-func: HTTP API for order intake.
import azure.functions as func

app = func.FunctionApp()


@app.route(route="orders", methods=["POST"])
def create_order(req: func.HttpRequest) -> func.HttpResponse:
    return func.HttpResponse("created", status_code=201)
