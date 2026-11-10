Use your ECC plugin capabilities to plan and execute the following project.
# Project target
Create a local application or service web scraper that monitors real estate listings.
1. Set the default target polygon area to cover the coastal regions of Palanga, Kunigiškės, and Šventoji.
2. Polygon area must be interactively changeable - adding, removing points and joining them into single plot.
3. If area is updated, it must be used as a new default, until other changes.
4. Save the scraped data (price, location, link, thumbnail, etc.) to a local SQLite database.
5. Generate a local web map service app with markers for each property.
6. Ensure mouse hover-over displays brief information and a clickable link to the actual listing.
7. Real estate sites might have bot/crawler protection, so the scraper must be able to handle CAPTCHA and other anti-bot measures.
8. Solution must be easily editable, expandable and scaleable in terms of adding new features and data sources.

# Programming framework
- Solution must be dynamic, lightweight and responsive.
- It must be done with easy to work programming framework, without any weird or custom dependencies.
- Used framework and dependencies must be safe and resilient in regards to possible security outside-of-network breaches, hacking and penetration attempts.
- NEVER install new packages or addons unless strictly necessary.
- Do NOT create abstract wrappers for single-use functions.
- Person maintaining it has programming experience, just not in website development area. 

# File structure and repository
- Files must be placed in a structured and well-organized manner to maintain professional-made structure.
- Include and sort files according to their usage - website, services, utils, settings, rules, agents, etc..
- Project will be stored via git - not needed, generatable or files containing secrets or credentials must be added to git ignore file.
- No file changes outside project directory.

# Delivery and Hosting
- Project must delivered as a dockerized solution - able to run on windows (development environment) and unraid server as a docker service.
- Solution must only be accessible from internal network, no outside access.

# Execution
- Use ECC or any other required plugin capabilities to plan and execute the following project.
- Generate a step-by-step task list internally, confirm the plan, then execute each step autonomously until the application is fully built, container-ready, and tested.
- While making a plan - do make any assumptions ask and clarify.
- Use Opus/Sonnet models for planning session and Haiku for plan implementation and agent-based executions.
- If needed suggest and add project, agent, execution and other actions rules to the ECC or any other plugin capabilities.
- Create a plan to have a certain milestones, that would be used as git commit / project gate stages - in case of unexpected stoppage, progress can be resumed.
- Prepare step-by-step local deployment and testing guide for the project.
