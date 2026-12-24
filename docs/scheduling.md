# Scheduling runs

Each run does one scrape and exits, so you can start it with cron, a systemd timer or any other
scheduler. The browser is visible, so the job needs access to a desktop session, and you may have
to complete a login or verification by hand. Do not let two runs overlap.

You can launch Upwork scraper via a bash script as a cron job. 

## Bash script

Create a `launch_upwork_scraper.sh` file and put it inside a `bin` folder in the project directory.

```commandline
#!/bin/bash
DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
parent="$(dirname "$DIR")"

# Run one scrape
cd "$parent"
nohup uv run upwork-scraper > /dev/null 2>&1 &
```
^ Edit the paths according to your virtual environment location.

Make the bash script executable:
```commandline
chmod +x bin/launch_upwork_scraper.sh
```

## Crontab

Edit your crontab to schedule the execution of the bash script. 

In the following example the scraper will be launched every 6 hours. So it should be run at minute 0 past every 6th hour. This means that the script will be run at 12:00 AM, 6:00 AM, 12:00 PM, and 6:00 PM every day

```commandline
0 */6 * * * /path/to/your/UpworkScraper/bin/launch_upwork_scraper.sh
```

You might have to add the following variables inside your crontab in order to launch the Chromedriver. See [here](https://stackoverflow.com/questions/50117377/selenium-with-chromedriver-doesnt-start-via-cron) for more info.
```commandline
SHELL=/bin/bash
PATH=/usr/local/bin:/usr/bin
DISPLAY=:0   
```

The values above are just examples. You need to replace them by finding your own values by issuing:
```
echo $SHELL
echo $PATH
env | grep "DISPLAY"
```
