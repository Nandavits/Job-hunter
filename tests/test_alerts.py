from jobhunter import alerts


def test_same_problem_is_emailed_once_per_12_hours():
    sent = []
    send = lambda subject, text: sent.append(subject) or True
    assert alerts.problem("ai-credits", "Your AI key has no credit left", "x", send=send)
    assert not alerts.problem("ai-credits", "Your AI key has no credit left", "x", send=send)
    assert alerts.problem("run-failed", "The job search run failed", "trace", send=send)
    assert sent == ["Your AI key has no credit left", "The job search run failed"]


def test_failed_send_is_tried_again_next_time():
    assert not alerts.problem("run-stuck", "stuck", send=lambda s, t: False)
    assert alerts.problem("run-stuck", "stuck", send=lambda s, t: True)
