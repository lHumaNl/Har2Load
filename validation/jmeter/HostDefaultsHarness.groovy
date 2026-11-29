// Object-level only. Never call start(), sample(), or execute an initializer or user artifact.
import groovy.json.JsonOutput
import org.apache.jmeter.JMeter
import org.apache.jmeter.config.ConfigTestElement
import org.apache.jmeter.control.ModuleController
import org.apache.jmeter.engine.PreCompiler
import org.apache.jmeter.engine.TreeCloner
import org.apache.jmeter.gui.tree.JMeterTreeModel
import org.apache.jmeter.modifiers.JSR223PreProcessor
import org.apache.jmeter.modifiers.UserParameters
import org.apache.jmeter.protocol.http.sampler.HTTPSamplerProxy
import org.apache.jmeter.protocol.java.sampler.JSR223Sampler
import org.apache.jmeter.samplers.SampleResult
import org.apache.jmeter.save.SaveService
import org.apache.jmeter.testbeans.TestBeanHelper
import org.apache.jmeter.threads.AbstractThreadGroup
import org.apache.jmeter.threads.JMeterContextService
import org.apache.jmeter.threads.JMeterVariables
import org.apache.jmeter.threads.TestCompiler
import org.apache.jmeter.util.JMeterUtils
import org.apache.jorphan.collections.SearchByClass
import org.apache.logging.log4j.Level
import org.apache.logging.log4j.LogManager
import org.apache.logging.log4j.core.LogEvent
import org.apache.logging.log4j.core.appender.AbstractAppender

class HostLogs extends AbstractAppender {
    final List<String> errors = []
    final List<String> warnings = []
    HostLogs() { super('HostLogs', null, null, true) }
    @Override void append(LogEvent e) {
        if (!e.loggerName.contains('JSR223')) return
        if (e.level.isMoreSpecificThan(Level.ERROR)) errors.add(e.message.formattedMessage)
        if (e.level == Level.WARN) warnings.add(e.message.formattedMessage)
    }
}

String mode = args[1]
assert mode in ['static', 'scalar', 'composed', 'shared']
def file = new File('synthetic.jmx')
def sha = java.security.MessageDigest.getInstance('SHA-256').digest(file.bytes).encodeHex().toString()
assert sha == args[2]
assert System.getProperty('java.specification.version') == '1.8'
System.setProperty(JMeter.JMETER_NON_GUI, 'true')
JMeterUtils.setJMeterHome(args[0])
JMeterUtils.loadJMeterProperties(args[0] + '/bin/jmeter.properties')
JMeterUtils.setLocale(Locale.ENGLISH)
assert JMeterUtils.getJMeterVersion() == '5.5'
SaveService.loadProperties()
def logs = new HostLogs()
logs.start()
def logging = LogManager.getContext(false)
logging.configuration.rootLogger.addAppender(logs, Level.WARN, null)
logging.configuration.rootLogger.setLevel(Level.WARN)
logging.updateLoggers()
def find = { tree, type ->
    def search = new SearchByClass(type)
    tree.traverse(search)
    search.searchResults as List
}
def one = { items -> assert items.size() == 1; items.first() }
def ctx = JMeterContextService.getContext()
def staticIds = ['entry', 'asset', 'return']
def scalarIds = ['producer', 'consumer']
def id = { it.getPropertyAsString('TestPlan.comments') }
def outcomes = []

def run = { boolean badHost ->
    def tree = SaveService.loadTree(file)
    def plan = one(tree.list())
    assert plan.userDefinedVariables == [mainHost: 'primary.invalid', host2: 'cdn.invalid']
    def edits = [mainHost: 'edited-primary.invalid', host2: badHost ? 'bad/host' : 'edited-cdn.invalid']
    plan.arguments.arguments.each { prop -> prop.objectValue.value = edits[prop.objectValue.name] }
    assert plan.userDefinedVariables == edits
    def defaults = one(tree.getTree(plan).list().findAll { it.getClass() == ConfigTestElement })
    assert defaults.getPropertyAsString('HTTPSampler.domain') == '${mainHost}'
    def raw = find(tree, HTTPSamplerProxy)
    def ids = mode == 'static' ? staticIds : mode == 'composed' ? staticIds + scalarIds : scalarIds
    assert raw.collect(id).sort() == ids.toSorted()
    raw.each { s -> assert s.domain == (id(s) in ['asset', 'consumer'] ? '${host2}' : '') }

    def gui = new JMeterTreeModel(new Object())
    gui.addSubTree(tree, gui.root)
    find(tree, ModuleController).each { it.resolveReplacementSubTree(gui.root); assert it.selectedNode }
    def converted = JMeter.convertSubTree(tree, true)
    converted.traverse(new PreCompiler())
    def initial = ctx.variables
    edits.each { k, v -> assert initial.get(k) == v }
    def groups = new SearchByClass(AbstractThreadGroup)
    converted.traverse(groups)
    // Mirror 5.5 startThreadGroup's scope assembly and worker clone, without starting it.
    def globals = converted.getTree(one(converted.list())).list().findAll { !(it instanceof AbstractThreadGroup) }
    assert groups.searchResults.size() == (mode in ['composed', 'shared'] ? 2 : 1)
    if (mode == 'shared') assert groups.searchResults*.name.toSet() == ['DebugTG_TF_First', 'DebugTG_TF_Second'].toSet()
    TestCompiler.initialize()
    def checked = []
    groups.searchResults.each { group ->
        def local = groups.getSubTree(group)
        local.add(group, globals)
        def cloner = new TreeCloner(true)
        local.traverse(cloner)
        def worker = cloner.clonedTree
        def compiler = new TestCompiler(worker)
        worker.traverse(compiler)
        def vars = new JMeterVariables()
        vars.putAll(initial)
        ctx.setVariables(vars)
        ctx.setThreadGroup(one(worker.list()))
        ctx.setSamplingStarted(true)
        if (mode == 'shared') {
            // Only the generated User Parameters processor is needed to expose the
            // caller-local configuration. Do not execute even the initializer sampler.
            def init = one(find(worker, JSR223Sampler))
            ctx.setCurrentSampler(init)
            def pkg = compiler.configureSampler(init)
            try {
                def params = one(pkg.preProcessors)
                assert params instanceof UserParameters
                TestBeanHelper.prepare(params)
                params.process()
            } finally { compiler.done(pkg) }
        }
        def suffix = mode == 'shared' && group.name == 'DebugTG_TF_Second' ? '-local' : ''
        def samplers = find(worker, HTTPSamplerProxy)
        def requestIds = samplers.collect(id)
        assert requestIds == staticIds || requestIds == scalarIds
        checked.addAll(requestIds)
        // Repeat on the same compiled samplers: a missing second response must not reuse
        // previously encoded path/query data; synthetic native status remains successful.
        (requestIds == scalarIds && !badHost ? [false, true] : [false]).each { missing ->
            samplers.each { s ->
                def rid = id(s)
                ctx.setCurrentSampler(s)
                def pkg = compiler.configureSampler(s)
                try {
                    assert s.domain == (rid in ['asset', 'consumer'] ? edits.host2 : edits.mainHost)
                    assert pkg.assertions.empty
                    logs.warnings.clear()
                    if (rid in scalarIds) {
                        def pre = one(pkg.preProcessors)
                        assert pre instanceof JSR223PreProcessor
                        TestBeanHelper.prepare(pre)
                        pre.process()
                    } else assert pkg.preProcessors.empty
                    String url = null
                    if (badHost && rid == 'consumer') {
                        assert logs.warnings == ['ERROR_REQUEST_RUNTIME']
                        try {
                            s.getUrl()
                            assert false: 'Invalid edited host must not leave a usable destination'
                        } catch (MalformedURLException expected) { /* no I/O */ }
                    } else {
                        def expected = [
                            entry: 'https://edited-primary.invalid:8443/entry/cdn.invalid?keep=%2F+z',
                            asset: 'http://edited-cdn.invalid:8081/asset/primary.invalid%2f?peer=cdn.invalid',
                            'return': 'http://edited-primary.invalid:8082/return/primary.invalid',
                            producer: 'https://edited-primary.invalid:9443/producer/cdn.invalid',
                            consumer: 'http://edited-cdn.invalid:8181/lookup/primary.invalid%2f/' +
                                (missing ? 'ERROR_token' : 'a%20%2F%2B%25%E9%9B%AA') +
                                '?literal=cdn.invalid%2B+&q=' +
                                (missing ? 'ERROR_token' : 'a+%2F%2B%25%E9%9B%AA')]
                        url = s.getUrl().toExternalForm()
                        assert url == expected[rid]
                        assert logs.warnings == (missing && rid == 'consumer' ?
                                ['ERROR_BINDING_p' + suffix, 'ERROR_BINDING_q' + suffix] : [])
                    }
                    if (rid == 'producer') {
                        def prev = new SampleResult()
                        prev.setSuccessful(true)
                        prev.setResponseCode('200')
                        prev.setResponseData(missing ? '{}' : '{"id":"a /+%雪"}', 'UTF-8')
                        ctx.setPreviousResult(prev)
                        def post = one(pkg.postProcessors)
                        TestBeanHelper.prepare(post)
                        post.process()
                        assert vars.get('token') == (missing ? 'ERROR_token' : 'a /+%雪')
                        assert prev.successful && prev.assertionResults.length == 0
                    }
                    assert logs.errors.empty
                    outcomes.add([group: group.name, request: rid, badHost: badHost,
                                  missing: missing, url: url, warnings: logs.warnings.toList()])
                } finally { compiler.done(pkg) }
            }
        }
    }
    assert checked.sort() == (mode == 'shared' ? ids + ids : ids).toSorted()
    ctx.clear()
}

run(false)
if (mode == 'scalar') run(true)
println(JsonOutput.toJson([status: 'passed', jmeter: JMeterUtils.getJMeterVersion(),
    java: System.getProperty('java.runtime.version'), sha256: sha, 'case': mode, checks: outcomes]))
