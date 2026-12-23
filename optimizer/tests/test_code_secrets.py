"""Passwords are taken out of the code before a model reads it."""
import pytest

from optimizer.code_secrets import Unreadable, hide_secrets

PLAIN = "hunter2secret"


def hidden(code, **others):
    """The code of one file without its passwords. `others`: more files by name."""
    files, _ = hide_secrets({"main.py": code, **others})
    return files["main.py"]


@pytest.mark.parametrize("name", [
    "password", "DB_PASSWORD", "passwd", "admin_pwd", "client_secret", "accessToken", "credential",
    "CREDENTIALS", "apikey", "OPENAI_API_KEY", "aws_access_key", "PRIVATE_KEY", "privateKey"])
def test_a_text_under_a_telling_name_is_hidden(name):
    assert hidden(f"{name} = 'never1'\n") == f'{name} = "[hidden]"\n'


@pytest.mark.parametrize("code, shown", [
    # assigned to
    ("password: str = 'never1'", 'password: str = "[hidden]"'),
    ("self.password = 'never1'", 'self.password = "[hidden]"'),
    ("a = password = 'never1'", 'a = password = "[hidden]"'),
    ("user, password = 'admin', 'never1'", "user, password = 'admin', \"[hidden]\""),
    ("[user, password] = 'admin', 'never1'", "[user, password] = 'admin', \"[hidden]\""),
    ("if (token := 'never1'): ...", 'if (token := "[hidden]"): ...'),
    ("password = b'never1'", 'password = "[hidden]"'),
    ("password = 'never' + '1' if x else None or r'never1'",
     'password = "[hidden]" + "[hidden]" if x else None or "[hidden]"'),
    ("password = f'never1{x}'", 'password = "[hidden]"'),
    ("tokens = ['never1', ('never2',)]", 'tokens = ["[hidden]", ("[hidden]",)]'),
    ("SECRETS = {'db': 'never1'}", "SECRETS = {'db': \"[hidden]\"}"),
    ("password = SecretStr('never1')", 'password = SecretStr("[hidden]")'),
    ("password = Field(default='never1', alias='DB_PASSWORD')",
     "password = Field(default=\"[hidden]\", alias='DB_PASSWORD')"),
    ("token = 'never1'.encode()", 'token = "[hidden]".encode()'),
    ("ä = 'ö'; password = 'never1'  # ü", "ä = 'ö'; password = \"[hidden]\"  # ü"),
    # passed as
    ("connect('db', password='never1')", "connect('db', password=\"[hidden]\")"),
    ("def f(user='x', password='never1', *, token='never2'): ...",
     "def f(user='x', password=\"[hidden]\", *, token=\"[hidden]\"): ..."),
    ("f = lambda a, pwd='never1': a", 'f = lambda a, pwd="[hidden]": a'),
    # stored under
    ("x = {'user': 'admin', 'password': 'never1'}",
     "x = {'user': 'admin', 'password': \"[hidden]\"}"),
    ("config['password'] = 'never1'", "config['password'] = \"[hidden]\""),
    ("headers = {'X-Api-Key': 'never1'}", "headers = {'X-Api-Key': \"[hidden]\"}"),
    ("data = [('password', 'never1')]", "data = [('password', \"[hidden]\")]"),
    ("setattr(x, 'password', 'never1')", "setattr(x, 'password', \"[hidden]\")"),
    # the default of a setting
    ("os.getenv('X_PASSWORD', 'never1')", "os.getenv('X_PASSWORD', \"[hidden]\")"),
    ("p = os.getenv(key='X_PASSWORD', default='never1')",
     "p = os.getenv(key='X_PASSWORD', default=\"[hidden]\")"),
    ("p = os.getenv('X_PASSWORD') or 'plain'", "p = os.getenv('X_PASSWORD') or \"[hidden]\""),
    ("password = os.getenv('X', 'never1')", "password = os.getenv('X', \"[hidden]\")"),
    ("password = os.environ['DB_PASSWORD']", "password = os.environ['DB_PASSWORD']"),
    # compared with
    ("if password == 'never1': ...", 'if password == "[hidden]": ...'),
    ("compare_digest(login.password.encode(), b'never1')",
     'compare_digest(login.password.encode(), "[hidden]")'),
])
def test_every_way_to_keep_a_password(code, shown):
    assert hidden(code) == shown


@pytest.mark.parametrize("code", [
    "name = 'plain'", "password = ''", "password = None", "password = os.getenv('DB_PASSWORD')",
    "password = config('DB_PASSWORD')", "password = env.str('DB_PASSWORD')",
    "token = requests.post('http://localhost:9000/x')", "app.post('/token')",
    "raise HTTPException(401, 'Invalid token')", "primary = 'x'", "x = {'user': 'admin'}",
    "def f(password, user='admin'): ...", "'''A password = 'x' in a description'''",
])
def test_other_texts_stay(code):
    assert hidden(code) == code


def test_the_same_value_is_hidden_in_every_file():
    files, _ = hide_secrets({
        "a.py": f"PASSWORD = '{PLAIN}'\n",
        "b.py": f"# it is {PLAIN}\nlogin('admin', '{PLAIN}')\nurl = 'x://me:{PLAIN}@db'\n"})
    assert files["b.py"] == ("# it is [hidden]\nlogin('admin', '[hidden]')\n"
                             "url = 'x://me:[hidden]@db'\n")


def test_a_short_value_is_hidden_only_at_its_place():
    assert hidden("PASSWORD = 'admin'\nrole = 'admin'\n") == (
        "PASSWORD = \"[hidden]\"\nrole = 'admin'\n")
    assert "sevenxx" in hidden("PASSWORD = 'sevenxx'\nrole = 'sevenxx'\n")
    assert "eight8xx" not in hidden("PASSWORD = 'eight8xx'\nrole = 'eight8xx'\n")


def test_a_word_that_the_code_uses_as_a_name_stays():
    code = "PASSWORD_FIELD = 'password'\ndef f(password):\n    return {'password': password}\n"
    assert hidden(code) == code.replace("= 'password'", '= "[hidden]"')
    code = "from shop.client_secrets import x\nSECRETS = ['client_secrets']\n"
    assert hidden(code).startswith("from shop.client_secrets import x\n")


def test_a_value_with_other_signs_is_hidden_as_it_is_written():
    code = "PASSWORD = 'pa\\'ss\\\\word'\nlogin('pa\\'ss\\\\word')\nlogin(\"pa'ss\\\\word\")\n"
    assert "ss" not in hidden(code).replace("PASSWORD", "").replace("password", "")


@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"])
def test_the_lines_keep_their_numbers(end):
    code = end.join(["KEY = 1", "PRIVATE_KEY = '''never1", "never2", "'''", "x = ('a'", "     'b')",
                     "token = ('never3'", "         'never4')", "last = 2"])
    lines = hidden(code).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    assert len(lines) == 9 and lines[8] == "last = 2" and "never" not in "".join(lines)


def test_a_password_inside_another_text():
    assert "never1" not in hidden("x = f\"{connect(password='never1')}\"\n")


def test_the_values_are_hidden_in_an_answer_too():
    _, hide = hide_secrets({"main.py": f"PASSWORD = '{PLAIN}'\nPWD = 'abc'\ndef password(): ...\n"})
    assert hide(f"it sends {PLAIN} and abc") == "it sends [hidden] and abc"
    assert hide("it keeps the password") == "it keeps the password"


@pytest.mark.parametrize("code", ["password = (", "x = '\0'", "x = " + "(" * 500 + ")" * 500])
def test_code_that_cannot_be_searched_is_refused(code):
    with pytest.raises(Unreadable):
        hide_secrets({"main.py": code})


def test_a_long_line_does_not_hang():
    line = "x" * 100_000
    assert line in hidden(f"PASSWORD = 'xxxxxxxxy'\n# {line}\n")
