"""Flask 表现层。浏览器与测试客户端调用相同的 JSON 接口；凭据保存在仅 HTTP 可读的会话 Cookie。"""

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import BadRequest, InternalServerError

from .application import ACTIONS
from .domain import STATUSES, RuleError, require
from .forms import FORMS, LABELS


def create_app(application):
    """组装同源网页、业务接口和错误处理器，不在视图函数中编写业务规则。"""
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 128 * 1024
    app.json.ensure_ascii = False
    app.json.sort_keys = False

    @app.get("/")
    def home():
        """提供课程原型的本地操作界面。"""
        return render_template(
            "index.html",
            config_data={
                "forms": FORMS,
                "labels": LABELS,
                "statuses": STATUSES,
                "roles": {key: ACTIONS[key].roles for key in FORMS},
                "tracked": [key for key, action in ACTIONS.items() if action.order_command],
            },
        )

    @app.post("/api/<command>")
    def invoke(command):
        """接受 JSON 指令，识别会话并在登录或退出时更新 Cookie。"""
        origin = request.headers.get("Origin")
        require(
            origin is None or origin == request.host_url.rstrip("/"),
            "请求来源无效",
            403,
        )
        require(request.is_json, "请使用 application/json", 415)
        token = request.cookies.get("hotel_session")
        body = request.get_json()
        result = application.dispatch(command, body, token)
        if command == "login":
            response = jsonify(result["user"])
            response.set_cookie(
                "hotel_session",
                result["token"],
                httponly=True,
                samesite="Strict",
                secure=request.is_secure,
                path="/",
            )
            return response
        response = jsonify(result)
        if command == "logout":
            response.delete_cookie("hotel_session", path="/")
        return response

    @app.errorhandler(RuleError)
    def invalid(error):
        """把业务失败及可安全公开的最新状态转换为标准 JSON 回应。"""
        return jsonify(error=str(error), **error.details), error.status

    @app.errorhandler(BadRequest)
    def invalid_json(error):
        """对损坏的 JSON 请求给出清晰的输入说明。"""
        return jsonify(error="JSON 请求格式错误"), 400

    @app.errorhandler(InternalServerError)
    def unavailable(error):
        """应用故障时提示用原请求标识恢复查询，避免重复提交。"""
        return jsonify(error="服务暂时无法完成请求。若已提交订单，请使用原请求标识查询结果。"), 500

    return app
