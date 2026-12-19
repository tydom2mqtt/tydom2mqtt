# FAQ

## Why tydom2mqtt?
Deltadore doesn't provide an official solution to make their hardware compatible with home automation solutions (Home-assistant...)

## How to reset my tydom password?
In october 2021, Deltadore has released a new version of its Tydom app (v4+) preventing to set or reset the Tydom password.

To set/reset your password, better download the previous version (v3+) which still allows to do it ([Aptoide link](https://tydom.fr.aptoide.com/app?store_name=aptoide-web&app_id=58618221)).

## How to prevent my tydom from communicating with Deltadore servers?
If you're concerned about your privacy, you can perform the following actions:
1. Configure you router to forbid your Tydom hub to access internet
2. Find your tydom local IP address and use it as `TYDOM_IP` value

## Why alarm motion sensor activity isn't reported?
- Alarm motion sensor activity isn't reported but when the alarm is fired then you get a cdata message so you can get the info (only when alarm is armed, pending and triggered).

## How do I control a Tyxal 1st generation alarm (CSX 40)?
1st generation Tyxal units do not accept the `alarmCmd` command used by Tyxal+
(they answer `HTTP 500`). tydom2mqtt detects them automatically from the
commands they declare (`partCmd` without `alarmCmd`) and drives them like the
Tydom app does:

| Home Assistant action | Sent to the alarm unit |
|---|---|
| Arm away | `alarmCmd` = `ON` |
| Arm home / Arm night | `partCmd` on part `TYDOM_ALARM_HOME_ZONE` / `TYDOM_ALARM_NIGHT_ZONE` |
| Arm custom bypass | `alarmCmd` = `FORCED_ON`: arms despite an open issue, faulty detectors are excluded |
| Disarm | `alarmCmd` = `OFF` |

No PIN is needed: `TYDOM_ALARM_PIN` can stay empty for these units.
If "Arm away" seems to do nothing, an issue is probably open (low battery,
detector not responding, opening left open): fix it, or use "Arm custom bypass".

## Which detector triggered my Tyxal alarm?
Alarm units that declare the `histo` command (Tyxal 1st generation) keep two
logs, exposed on the alarm device:

| Entity | Content |
|---|---|
| `Last alarm event` | intrusions, fire alarms, low batteries, supervision faults, acknowledgements, with the product involved (e.g. `Intrusion - Living room (motion detector)`) |
| `Last arming` | arming / disarming, with the remote, keypad or Tydom used |
| `systAlarmDefect` | alarm memory: an alarm was triggered and not acknowledged yet |
| `Acknowledge alarm` button | clears the alarm memory |
| `Read alarm logs` button | reads both logs now |
| `Alarm logs unavailable` | the Tydom stopped answering log requests |

The last 5 events of each log are in the `history` attribute. Products that do
not show in the Tydom app (motion detectors, outdoor siren) do appear in the
logs. The logs are read once at startup, then a few seconds after each alarm
change (arming, disarming, trigger, fault): the unit answers slowly over radio,
and the Tydom may stop answering when polled too often.

If `Alarm logs unavailable` turns on, the alarm keeps working but its logs
cannot be read until the Tydom is restarted (unplugged for 10 s).

## How to give a fixed IP to my device?
Depending on your internet box, your tydom may change IP when reconnecting and lose the connection with Home Assistant.
There is nothing in ([the official documentation](https://www.deltadore.fr/data/product_files/6700116/documents/notices/Install/fr/web_2705309_Rev2_Not_TYDOM_Home-EN_FR-rev02.pdf)) that explains this.
But your tydom has an accessible server where you can configure a fixed IP for it, look at the IPs on your router to find it then

![00](https://github.com/user-attachments/assets/8ef1edcd-aecf-4553-8ce1-3a27a1341f5a)
![01](https://github.com/user-attachments/assets/d8c22d3c-1f6f-436e-8050-0b24aa5489ab)
![02](https://github.com/user-attachments/assets/2c481a5f-51f7-4623-995b-9476baf9cdf4)
![03](https://github.com/user-attachments/assets/bc4dd270-c137-4ba7-8e62-c753f4834c30)

## How to make my Tydom completely offline?
Your Tydom works perfectly without any interaction with DELTADORE. You can of course still update the firmware with the app. But in terms of security and privacy, you'll gain a lot! To do this, simply block two domain names that allow data exchange:
- mediation.tydom.com
- mediation2.tydom.com

Using a DNS gateway like ([Pihole](https://github.com/pi-hole/pi-hole)), you can easily do this. And you'll have a functional Tydom locally :)

