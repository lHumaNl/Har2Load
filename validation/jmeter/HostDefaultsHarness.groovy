// Inspect generated static plans only. Never call start(), sample(), or a processor.
import groovy.json.JsonOutput
import org.apache.jmeter.JMeter
import org.apache.jmeter.config.ConfigTestElement
import org.apache.jmeter.control.ModuleController
import org.apache.jmeter.engine.PreCompiler
import org.apache.jmeter.engine.TreeCloner
import org.apache.jmeter.gui.tree.JMeterTreeModel
import org.apache.jmeter.protocol.http.sampler.HTTPSamplerProxy
import org.apache.jmeter.save.SaveService
import org.apache.jmeter.threads.AbstractThreadGroup
import org.apache.jmeter.threads.JMeterContextService
import org.apache.jmeter.threads.JMeterVariables
import org.apache.jmeter.threads.TestCompiler
import org.apache.jmeter.util.JMeterUtils
import org.apache.jorphan.collections.SearchByClass

String mode = args[1]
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
def find = { tree, type ->
    def search = new SearchByClass(type)
    tree.traverse(search)
    search.searchResults as List
}
def one = { items -> assert items.size() == 1; items.first() }
def tree = SaveService.loadTree(file)
def plan = one(tree.list())
assert plan.userDefinedVariables == [mainHost: 'primary.invalid', host2: 'cdn.invalid']
def edits = [mainHost: 'edited-primary.invalid', host2: 'edited-cdn.invalid']
plan.arguments.arguments.each { prop -> prop.objectValue.value = edits[prop.objectValue.name] }
assert plan.userDefinedVariables == edits
def defaults = one(tree.getTree(plan).list().findAll { it.getClass() == ConfigTestElement })
assert defaults.getPropertyAsString('HTTPSampler.domain') == '${mainHost}'
def gui = new JMeterTreeModel(new Object())
gui.addSubTree(tree, gui.root)
def modules = find(tree, ModuleController)
def targets = modules.collect {
    it.resolveReplacementSubTree(gui.root)
    assert it.selectedNode != null
    it.selectedNode.testElement
}
def status = 'passed'
def checks = []
def validStaticRoutes = targets*.getPropertyAsString('TestPlan.comments') == ['enter', 'browse']
if (mode == 'duplicate') {
    assert !validStaticRoutes
    assert targets.size() == 2 && targets[0].is(targets[1])
    assert targets*.getPropertyAsString('TestPlan.comments') == ['enter', 'enter']
    status = 'duplicate target rejected'
} else {
    if (mode == 'static') {
        assert validStaticRoutes
    } else {
        assert targets*.name.sort() == (mode == 'shared' ?
            ['TF_Common', 'TF_Common', 'TF_First', 'TF_Second'] : ['TF_First', 'TF_Second'])
    }
    def ctx = JMeterContextService.getContext()
    def converted = JMeter.convertSubTree(tree, true)
    converted.traverse(new PreCompiler())
    def initial = ctx.variables
    edits.each { key, value -> assert initial.get(key) == value }
    def groups = new SearchByClass(AbstractThreadGroup)
    converted.traverse(groups)
    def globals = converted.getTree(one(converted.list())).list().findAll { !(it instanceof AbstractThreadGroup) }
    assert groups.searchResults.size() == (mode == 'static' ? 1 : 2)
    if (mode != 'static') assert groups.searchResults*.name.toSet() == ['DebugTG_TF_First', 'DebugTG_TF_Second'].toSet()
    TestCompiler.initialize()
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
        def segment = mode == 'static' ? 'entry' : group.name == 'DebugTG_TF_First' ? 'first' : 'second'
        def expected = [
            entry: "https://edited-primary.invalid:8443/${segment}/cdn.invalid?keep=%2F+z".toString(),
            asset: 'http://edited-cdn.invalid:8081/asset/primary.invalid%2f?peer=cdn.invalid',
            'return': 'http://edited-primary.invalid:8082/return/primary.invalid']
        def samplers = find(worker, HTTPSamplerProxy)
        // Historical static layouts retain private exchange IDs in this property.
        assert samplers.collect { it.getPropertyAsString('TestPlan.comments') } == expected.keySet().toList()
        samplers.each { sampler ->
            ctx.setCurrentSampler(sampler)
            def pkg = compiler.configureSampler(sampler)
            try {
                assert pkg.preProcessors.empty && pkg.postProcessors.empty && pkg.assertions.empty
                def rid = sampler.getPropertyAsString('TestPlan.comments')
                def url = sampler.getUrl().toExternalForm()
                assert url == expected[rid]
                checks.add([group: group.name, request: rid, url: url])
            } finally { compiler.done(pkg) }
        }
    }
    ctx.clear()
}
println(JsonOutput.toJson([status: status, jmeter: JMeterUtils.getJMeterVersion(),
    java: System.getProperty('java.runtime.version'), sha256: sha, 'case': mode, checks: checks]))
