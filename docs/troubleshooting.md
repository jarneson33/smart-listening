# Troubleshooting

← Back to the [Smart Listening README](../README.md)

## Nothing answers

- Is the **Smart Listening** switch on? It turns off after every firmware install
- Is the device's **Assistant** set to the pipeline that uses the Smart Listening agent? If the pipeline was renamed, re-select it
- Turn on the decision log and speak. No new line means the request never reached Smart Listening (check the pipeline); a line with `"answer": false` shows how it was judged

## A timer request went to the agent instead

Read the decision log line: the `timer` field shows the classifier's choice (`action`), its score (`p`) and any `error` (for example "no duration"). Lower the timer threshold a little if real timer commands score just below it, or say the duration in plain numbers.

## The assistant says it isn't available

The main agent and the backup (if any) both failed. Check **Settings → Repairs**, and the `agent_error` and `backup_error` fields in the decision log. A missing agent usually means its integration failed to load: for MCP Assist, check that the server it connects to is running.

## The name is missing from transcripts

Speech detection can clip the first word, so "Nova, what time is it?" arrives as "what time is it?". Use a wake word model for the name: it then supplies the name as a hint. If your speech-to-text engine misspells the name in the same way each time, add the misspelling as an extra name.

## It answers the TV

Read the decision log for those lines. If the classifier scored them above the request threshold, raise it. If they have a `wake_hint`, raise the wake word threshold. Threshold tuning is covered in the [configuration reference](configuration.md#tuning-the-thresholds).

## Button requests are being judged

They should not be: button requests pass straight through. If they are judged, the device's run flag is stuck. Reboot the device, and please open an issue with the decision log lines.

## Turning it off

Switch **Smart Listening** off on a device for the stock wake word behaviour. To remove it entirely, remove the package from the device YAML, reinstall the firmware, and set the device's assistant back to your usual pipeline.
