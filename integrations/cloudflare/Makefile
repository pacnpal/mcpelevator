SDK ?= mcpe-recipe

.PHONY: build test
build:
	@mkdir -p dist/org.mcpelevator
	@$(SDK) pack-blueprint manifest.json plugin.py > dist/org.mcpelevator/cloudflare.json.tmp
	@mv dist/org.mcpelevator/cloudflare.json.tmp dist/org.mcpelevator/cloudflare.json

test:
	python -m unittest discover -s tests -v
