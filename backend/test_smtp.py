import smtplib, ssl
from dotenv import dotenv_values

c = dotenv_values(".env")
try:
    s = smtplib.SMTP(c["SMTP_HOST"], int(c["SMTP_PORT"]), timeout=15)
    s.starttls(context=ssl.create_default_context())
    s.login(c["SMTP_USERNAME"], c["SMTP_PASSWORD"])
    print("LOGIN OK")
    s.quit()
except Exception as e:
    print(type(e).__name__, e)