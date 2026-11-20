import json, environment_contracts as E
def test_req_that_is_a_free_input_is_refused(tmp_path):
    (tmp_path/"input/docs").mkdir(parents=True); (tmp_path/"input/docs/a.md").write_text("any text\n")
    (tmp_path/"input/verification").mkdir(parents=True)
    ports={"clk":{"direction":"input","bits":[1]},"rst_ni":{"direction":"input","bits":[2]},
           "data_i":{"direction":"input","bits":[3]},"mode_i":{"direction":"input","bits":[4]}}
    (tmp_path/E.FILE).write_text(json.dumps({"contracts":[{"kind":"req_ack_no_ack_without_req","req":"mode_i","ack":"data_i",
        "clock":"clk","resets":["rst_ni"],"source":[{"file":"input/docs/a.md","line":1}]}]}))
    import pytest
    with pytest.raises(E.Refusal):
        E.load(tmp_path, ports)
