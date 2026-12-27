const path = require('node:path')
const semver = require(path.join(process.argv[2], 'node_modules', 'semver'))

const answers = require('node:fs')
  .readFileSync(0, 'utf8')
  .split('\n')
  .filter(Boolean)
  .map((line) => {
    const [range, version] = JSON.parse(line)
    if (!semver.valid(version)) return 'no version'
    if (semver.validRange(range) === null) return 'no constraint'
    return semver.satisfies(version, range) ? 'yes' : 'no'
  })
process.stdout.write(`${answers.join('\n')}\n`)
