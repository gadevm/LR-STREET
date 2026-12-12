class PrivatePages:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith(("/orders/", "/checkout/", "/account/", "/admin/", "/stock/")):
            response["Cache-Control"] = "private, no-store"
            response["Referrer-Policy"] = "same-origin"
            response["X-Robots-Tag"] = "noindex, nofollow"
        elif not request.path.startswith("/static/"):
            response.setdefault("Cache-Control", "private, no-cache")
        return response
