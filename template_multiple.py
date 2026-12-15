from utils_instrumentations import load_instrumentations
import utils_icc
import env_vars

class TemplateMultiple:

    pkg = None
    targets = None
    sources = None
    tool = None
    instrumentations = {}
    mains = set()
    main = None
    activity_dialogs = {}

    @staticmethod
    def initialize(pkg, tool, model=None, ablation='full'):
        TemplateMultiple.pkg = pkg
        TemplateMultiple.tool = tool
        TemplateMultiple.apk_name = env_vars.apks[pkg]
        TemplateMultiple.targets, TemplateMultiple.sources = utils_icc.load_ctg(env_vars.apks[pkg]['apk_name'])
        pkg_instrumentations = load_instrumentations(pkg, model=model, ablation=ablation)
        print("\nLoaded instrumentations for", len(pkg_instrumentations), "activitie(s).\n")
        print(pkg_instrumentations)

        print("Env vars state:\n", env_vars.apks[pkg])
        for act in pkg_instrumentations:
            if act in env_vars.apks[pkg][TemplateMultiple.tool]['unreachable']:
                TemplateMultiple.instrumentations[act] = pkg_instrumentations[act]

        print("\nFound", env_vars.apks[pkg]['mains'], "main activitie(s).\n")
        for k in env_vars.apks[pkg]['mains']:
            TemplateMultiple.mains.add(k)
            if env_vars.apks[pkg]['mains'][k] != '':
                TemplateMultiple.mains.add(env_vars.apks[pkg]['mains'][k])
        TemplateMultiple.main = env_vars.apks[pkg]['main'][1]

        TemplateMultiple.activity_dialogs = TemplateMultiple.find_dialog_for_target()


    @staticmethod
    def find_dialog_for_target():

        TemplateMultiple.activity_dialogs = {}
        for m in TemplateMultiple.mains:
            TemplateMultiple.activity_dialogs[m] = set()

        non_main_reachables = set(
            env_vars.apks[TemplateMultiple.pkg][TemplateMultiple.tool]['reachable']).difference(set(TemplateMultiple.mains))
        found_reachable = set()

        print("\n[template_multiple] Instrumentations to find dialog for", TemplateMultiple.instrumentations)
        for target in TemplateMultiple.instrumentations:
            
            print("\n[template_multiple] Finding source activity for", target)
            try:

                # skip instrumentation for already reachable activities
                # because some reachable activities were mistakenly extracted
                if target not in env_vars.apks[TemplateMultiple.pkg][TemplateMultiple.tool]['unreachable']:
                    continue

                if target not in TemplateMultiple.sources:
                    print(f"[template_multiple] No incoming ICC edges for {target}. Mapping to main activity.")
                    for m in TemplateMultiple.mains:
                        TemplateMultiple.activity_dialogs[m].add(target)
                    continue

                for caller in TemplateMultiple.sources[target]:
                    if caller in non_main_reachables:
                        print('[template_multiple]', target, 'reachable by', TemplateMultiple.tool, 'from', caller)
                        if caller not in TemplateMultiple.activity_dialogs:
                            TemplateMultiple.activity_dialogs[caller] = set()
                        TemplateMultiple.activity_dialogs[caller].add(target)
                        found_reachable.add(target)
                        # break

                if target not in found_reachable:
                    print('[template_multiple]', target, 'NOT reachable! Mapping to main activity.')
                    for m in TemplateMultiple.mains:
                        TemplateMultiple.activity_dialogs[m].add(target)
            except Exception as e:
                print("[template_multiple] exception when finding source activity for", target)

        print("\n[template_multiple] Finished finding source activities for all instrumentations.\n")
        return TemplateMultiple.activity_dialogs


    prefix = """
    console.log = function(message) { send(message); };
    let currentDialog = null;
    
    Java.perform(function () {
        
        const Dialog = Java.use('android.app.Dialog');
        const LinearLayout = Java.use('android.widget.LinearLayout');
        const GridLayout = Java.use('android.widget.GridLayout');
        const TextView = Java.use('android.widget.TextView');
        const ScrollView = Java.use('android.widget.ScrollView');
        const Button = Java.use('android.widget.Button');
        const OnClickListener = Java.use('android.view.View$OnClickListener');
        const JavaString = Java.use('java.lang.String');
        const LayoutParams = Java.use('android.widget.LinearLayout$LayoutParams');
        const ViewGroup = Java.use('android.view.ViewGroup');
        const Color = Java.use('android.graphics.Color');
        const Gravity = Java.use('android.view.Gravity');
        
        const functionMap = {};
        
    """

    create_dialog = """
                    // Create custom dialog
                    const dialog = Dialog.$new(activity);
                    const scrollView = ScrollView.$new(activity);
    
                    // Create main layout
                    const mainLayout = LinearLayout.$new(activity);
                    mainLayout.setOrientation(LinearLayout.VERTICAL.value);
                    mainLayout.setPadding(50, 50, 50, 50);
    
                    // Create title text
                    const titleText = TextView.$new(activity);
                    titleText.setText(JavaString.$new("Instrumented Transitions to Unreachable Activities"));
                    titleText.setTextSize(18);
                    titleText.setGravity(Gravity.CENTER.value);
                    titleText.setPadding(0, 0, 0, 30);
                    mainLayout.addView(titleText);
                    
                    const gridLayout = GridLayout.$new(activity);
                    gridLayout.setColumnCount(3); 
                    gridLayout.setOrientation(GridLayout.HORIZONTAL.value);
                    gridLayout.setUseDefaultMargins(true);
    
                    // Create message text
                    const messageText = TextView.$new(activity);
                    messageText.setText(JavaString.$new("This custom dialog was created with Frida. Choose an option:"));
                    messageText.setTextSize(14);
                    messageText.setGravity(Gravity.CENTER.value);
                    messageText.setPadding(0, 0, 0, 30);
                    mainLayout.addView(messageText);
    
                    // Create horizontal layout for bottom buttons (Cancel/OK)
                    const bottomLayout = LinearLayout.$new(activity);
                    bottomLayout.setOrientation(LinearLayout.HORIZONTAL.value);
                    bottomLayout.setGravity(Gravity.CENTER.value);
                    bottomLayout.setPadding(0, 20, 0, 0);
    
                    // Cancel button
                    const cancelButton = Button.$new(activity);
                    cancelButton.setText(JavaString.$new("Cancel"));
                    cancelButton.setTextColor(Color.RED.value);
                    
                    const cancelParams = LayoutParams.$new(
                        LayoutParams.WRAP_CONTENT.value,
                        LayoutParams.WRAP_CONTENT.value
                    );
                    cancelParams.setMargins(0, 0, 20, 0);
                    cancelButton.setLayoutParams(cancelParams);
    
                    const cancelListener = Java.registerClass({
                        name: 'com.frida.CancelListener_' + Date.now(),  // Ensure unique class name
                        implements: [OnClickListener],
                        methods: {
                            onClick: function(view) {
                                console.log('[+] Cancel button clicked - Dialog dismissed');
                                dialog.dismiss();
                            }
                        }
                    });
                    cancelButton.setOnClickListener(cancelListener.$new());
                    
                    // Add bottom buttons to layout
                    bottomLayout.addView(cancelButton);
                    mainLayout.addView(bottomLayout);
    """

    suffix = """
    });"""

    @staticmethod
    def create_button_and_handler(target_activity, count):
        # Keep the original (dotted) name for dict/identifier lookups; the
        # mangled (underscored) name is only safe for JS identifiers. Do NOT
        # reconstruct the original via .replace('_', '.') — activity names can
        # contain real underscores (e.g. com.baogong.app_auth...), which the
        # round-trip would corrupt into a missing key.
        original_activity = target_activity
        target_activity = target_activity.replace(".", "_")
        btn = "button_"+target_activity
        btn_code = ("""
                    
                    const """+btn+""" = Button.$new(activity);
                    
                    // """+btn+""".setText(JavaString.$new('"""+original_activity+"""'));
                    """+btn+""".setText(JavaString.$new('"""+str(count)+"""')); // use number instead of gridView
                    
                    """+btn+""".setContentDescription(JavaString.$new('btn_transition_"""+target_activity+"""'));
                    
                    // Set button styling
                    // change width from MATCH_PARENT to WRAP_CONTENT grid layout
                    const """+btn+"""Params = LayoutParams.$new(LayoutParams.WRAP_CONTENT.value, LayoutParams.WRAP_CONTENT.value);
                    """+btn+"""Params.setMargins(0, 0, 0, 0);
                    """+btn+""".setLayoutParams("""+btn+"""Params);
                    
                    // Create click listener for each button
                    const clickListener"""+btn+""" = Java.registerClass({
                        name: 'com.sec.android.easyMover.FridaButtonListener_""" + target_activity + """', // need to parameterize the index!
                        implements: [OnClickListener],
                        methods: {
                            onClick: function (view) {
                                // Add custom logic for other buttons here
                                console.log('[*] Button pressed');
                                
                                """+TemplateMultiple.instrumentations[original_activity]+"""
                                    
                            }
                        }
                    });
    
                    """+btn+""".setOnClickListener(clickListener"""+btn+""".$new());
                    
                    // mainLayout.addView("""+btn+""");
                    gridLayout.addView("""+btn+""");
        """)
        return btn_code

    @staticmethod
    def instrument_dialog_activity(activity_to_instrument, n):

        # Preserve the original (dotted) name for dict/functionMap keys; the
        # mangled (underscored) name is only for the JS function identifier.
        # Activity names can contain real underscores, so reconstructing the
        # original via .replace('_', '.') would corrupt the key.
        original_activity = activity_to_instrument
        activity_to_instrument = activity_to_instrument.replace(".", "_")

        # hook onResume to setup dialog
        to_instrument = '''
        function showDialog_'''+activity_to_instrument + '''(activity_instance){
                
            const className = activity_instance.getClass().getName();
            console.log("[*] Instrumenting dialog for: " + className);
            
            const activity = Java.retain(activity_instance);
        
            Java.scheduleOnMainThread(function () {
                try {
                    console.log('[*] Running on main thread');
                    
                    if (currentDialog !== null) {
                        try {
                            currentDialog.dismiss();
                            console.log('[*] Previous dialog dismissed before showing new one.');
                        } catch (e) {
                            console.log('[!] Failed to dismiss previous dialog:', e);
                        }
                    }
                    ''' + TemplateMultiple.create_dialog

        # iteratively add button
        count = 1
        for t in TemplateMultiple.activity_dialogs[original_activity]:
            to_instrument += TemplateMultiple.create_button_and_handler(t, count)
            count += 1

        # wrap up dialog
        to_instrument += '''
    
                    // Set the custom layout to dialog
                    mainLayout.addView(gridLayout);
                    scrollView.addView(mainLayout);
                    dialog.setContentView(scrollView);
                    dialog.show();
                    currentDialog = dialog;
                    
                    console.log('[+] Custom dialog with multiple buttons shown successfully');
                } catch (e) {
                    console.error('[-] Error in UI thread:', e);
                } finally {
                    // activity.$dispose();  
                }
            });
        }
        
        functionMap["'''+ original_activity +'''"] = showDialog_'''+ activity_to_instrument +''';
    '''
        return to_instrument

    # androidx.appcompat.app.AppCompatActivity only works for Android >= 10!
    check_activity = """
        console.log(Object.keys(functionMap));
    
        const SuperActivity = Java.use("android.app.Activity");
        SuperActivity.onResume.implementation = function () {
            this.onResume(); // call original
    
            const className = this.getClass().getName();
            console.log("[*] Super onResume from: " + className);
            if (className in functionMap){
                console.log("Calling: " + functionMap[className].name);
                functionMap[className](this);
            }
        };
        
    """

    @staticmethod
    def generate_instrumentation():
        print("Generating dialogs with instrumentated edges.")
        to_instrument = TemplateMultiple.prefix

        for i, a in enumerate(TemplateMultiple.activity_dialogs):
            # if 'EngagedPeopleListActivity' in a:
            #     continue
            to_instrument += TemplateMultiple.instrument_dialog_activity(a, i)

        to_instrument += TemplateMultiple.check_activity
        to_instrument += TemplateMultiple.suffix
        return to_instrument

# session = attach(dev, pkg)
# to_instrument = prefix + \
#     instrument_dialog_activity("org.wordpress.android.ui.comments.unified.UnifiedCommentsActivity", 1) + \
#     instrument_dialog_activity("org.wordpress.android.ui.media.MediaBrowserActivity", 2) + \
#     instrument_dialog_activity("org.wordpress.android.ui.main.WPMainActivity", 3) + \
#     suffix

# to_instrument_buggy = """
# Java.perform(function() {
#     console.log("[*] Starting instrumentation for TransPortActivity");
#
#     // Storage for class references to avoid repeated lookups
#     var classRefs = {};
#
#     // Helper function to safely get Java class references
#     function getClass(className) {
#         if (!classRefs[className]) {
#             try {
#                 classRefs[className] = Java.use(className);
#                 console.log("[+] Successfully loaded class: " + className);
#             } catch (e) {
#                 console.log("[-] Failed to load class: " + className + ", Error: " + e);
#                 return null;
#             }
#         }
#         return classRefs[className];
#     }
#
#     // Hook TransPortActivity methods to bypass checks
#     var TransPortActivity = getClass("com.sec.android.easyMover.ui.TransPortActivity");
#     if (TransPortActivity) {
#         // Hook applicationStartCheck to bypass connectivity check
#         if (TransPortActivity.applicationStartCheck) {
#             TransPortActivity.applicationStartCheck.implementation = function() {
#                 console.log("[+] Bypassing applicationStartCheck");
#                 return;
#             };
#         }
#
#         // Hook checkUnexpectedTerminated to prevent early termination
#         if (TransPortActivity.checkUnexpectedTerminated) {
#             TransPortActivity.checkUnexpectedTerminated.implementation = function() {
#                 console.log("[+] Bypassing checkUnexpectedTerminated, returning false");
#                 return false;
#             };
#         }
#     }
#
#     // Hook D2dManager to make getDeviceInfoCheck always return true
#     var D2dManager = getClass("com.sec.android.easyMover.wireless.D2dManager");
#     if (D2dManager && D2dManager.getDeviceInfoCheck) {
#         D2dManager.getDeviceInfoCheck.implementation = function() {
#             console.log("[+] Forced D2dManager.getDeviceInfoCheck to return true");
#             return true;
#         };
#     }
#
#     // Initialize MainDataModel with required values
#     function setupMainDataModel() {
#         try {
#             var MainDataModel = getClass("com.sec.android.easyMover.host.MainDataModel");
#             if (!MainDataModel) return false;
#
#             // Get the singleton instance
#             var mainDataModelInstance = null;
#             try {
#                 mainDataModelInstance = MainDataModel.getInstance();
#                 console.log("[+] Got MainDataModel instance");
#             } catch (e) {
#                 console.log("[-] Error getting MainDataModel instance: " + e);
#                 return false;
#             }
#
#             if (!mainDataModelInstance) {
#                 console.log("[-] MainDataModel instance is null");
#                 return false;
#             }
#
#             // Set service type to ExStorage
#             var ServiceType = getClass("com.sec.android.easyMoverCommon.type.ServiceType");
#             if (!ServiceType) return false;
#
#             try {
#                 // We need to use the static field reference correctly
#                 mainDataModelInstance.setServiceType(ServiceType.ExStorage.value);
#                 console.log("[+] Set service type to ExStorage");
#             } catch (e) {
#                 console.log("[-] Error setting service type: " + e);
#                 // Try alternate approach if the first fails
#                 try {
#                     // Access the enum properly
#                     var exStorageType = ServiceType.valueOf("ExStorage");
#                     mainDataModelInstance.setServiceType(exStorageType);
#                     console.log("[+] Set service type to ExStorage (alternate method)");
#                 } catch (e2) {
#                     console.log("[-] Failed to set service type (alternate method): " + e2);
#                     return false;
#                 }
#             }
#
#             // Add job items
#             try {
#                 var jobItems = mainDataModelInstance.getJobItems();
#                 if (!jobItems) {
#                     console.log("[-] JobItems is null");
#                     var ObjItems = getClass("com.sec.android.easyMoverCommon.model.ObjItems");
#                     if (!ObjItems) return false;
#
#                     jobItems = ObjItems.$new();
#                     // Attempt to set the items to the model if it was null
#                     mainDataModelInstance.setJobItems(jobItems);
#                 }
#
#                 // Create a dummy item
#                 var CategoryType = getClass("com.sec.android.easyMoverCommon.data.CategoryType");
#                 var ObjItem = getClass("com.sec.android.easyMoverCommon.model.ObjItem");
#                 if (!CategoryType || !ObjItem) return false;
#
#                 // Try to add an item with proper enum value for CONTACTS
#                 try {
#                     var contactsType = CategoryType.CONTACTS.value;
#                     var dummyItem = ObjItem.$new(contactsType, 1, 1000);
#                     jobItems.addItem(dummyItem);
#                     console.log("[+] Added CONTACTS job item");
#                 } catch (e) {
#                     console.log("[-] Error adding CONTACTS item: " + e);
#                     // Fallback: try to use valueOf
#                     try {
#                         var contactsType = CategoryType.valueOf("CONTACTS");
#                         var dummyItem = ObjItem.$new(contactsType, 1, 1000);
#                         jobItems.addItem(dummyItem);
#                         console.log("[+] Added CONTACTS job item (alternate method)");
#                     } catch (e2) {
#                         console.log("[-] Failed to add job item (alternate method): " + e2);
#                     }
#                 }
#
#                 return true;
#             } catch (e) {
#                 console.log("[-] Error setting up job items: " + e);
#                 return false;
#             }
#         } catch (e) {
#             console.log("[-] Error in setupMainDataModel: " + e);
#             return false;
#         }
#     }
#
#     // Launch the TransPortActivity
#     function launchActivity() {
#         try {
#             console.log("[*] Preparing to launch TransPortActivity");
#
#             // Get application context
#             var ActivityThread = getClass("android.app.ActivityThread");
#             if (!ActivityThread) return false;
#
#             var currentApplication = ActivityThread.currentApplication();
#             if (!currentApplication) {
#                 console.log("[-] Failed to get current application");
#                 return false;
#             }
#
#             var context = currentApplication.getApplicationContext();
#             if (!context) {
#                 console.log("[-] Failed to get application context");
#                 return false;
#             }
#
#             // Create intent
#             var Intent = getClass("android.content.Intent");
#             if (!Intent) return false;
#
#             var intent = null;
#             try {
#                 // Try to create the intent directly
#                 intent = Intent.$new(context, Java.use("com.sec.android.easyMover.ui.TransPortActivity").class);
#             } catch (e) {
#                 console.log("[-] Error creating intent with class reference: " + e);
#                 // Fallback: create intent with class name string
#                 try {
#                     intent = Intent.$new();
#                     intent.setClassName(context.getPackageName(),
#                                        "com.sec.android.easyMover.ui.TransPortActivity");
#                 } catch (e2) {
#                     console.log("[-] Failed to create intent (alternate method): " + e2);
#                     return false;
#                 }
#             }
#
#             // Add FLAG_ACTIVITY_NEW_TASK
#             try {
#                 var intentFlags = Intent.FLAG_ACTIVITY_NEW_TASK.value;
#                 intent.addFlags(intentFlags);
#             } catch (e) {
#                 console.log("[-] Error adding flag: " + e);
#                 // Try hardcoded flag value
#                 intent.addFlags(0x10000000);  // FLAG_ACTIVITY_NEW_TASK value
#             }
#
#             // Start the activity
#             context.startActivity(intent);
#             console.log("[+] Successfully launched TransPortActivity");
#             return true;
#         } catch (e) {
#             console.log("[-] Error in launchActivity: " + e);
#             return false;
#         }
#     }
#
#     // Execute with a small delay to ensure app is ready
#     setTimeout(function() {
#         console.log("[*] Starting TransPortActivity launch sequence");
#         setupMainDataModel();
#         launchActivity();
#     }, 1000);
# });
# """
#
# to_instrument_super = """
# Java.perform(function () {
#     const SuperActivity = Java.use("androidx.appcompat.app.AppCompatActivity");
#
#     SuperActivity.onResume.implementation = function () {
#         this.onResume(); // call original
#
#         const className = this.getClass().getName();
#         console.log("[*] Super onResume from: " + className);
#
#     };
# });
# """
#
# to_instrument_single = prefix + \
#     instrument_dialog_activity('org.wordpress.android.ui.accounts.LoginActivity', 0) + \
#     suffix

# if __name__ == '__main__':
#
#     dev = frida.get_usb_device()
#     pid = dev.spawn([pkg])
#     session = dev.attach(pid)
#
#     # $ANDROID_HOME/emulator/emulator -avd Pixel_XL -no-snapshot-save
#     # adb shell chmod +x /data/local/tmp/frida-server && adb shell /data/local/tmp/frida-server &
#
#     to_instrument = generate_instrumentation()
#     script = session.create_script(to_instrument)
#     # script = session.create_script(to_instrument_super)
#
#     def load_script():
#         print("Reloading script")
#         global script
#         to_instrument = generate_instrumentation()
#         script = session.create_script(to_instrument)
#         # script = session.create_script(to_instrument_super)
#         script.on('message', on_message)
#         script.load()
#
#     # def trigger_button():
#     #     d = u2.connect()
#     #     btn = d(description="btnTestTransition")
#
#         # attempt = 0
#         # while attempt <= 3:
#         #     attempt += 1
#         #     try:
#         #         if btn.exists:
#         #             btn.click()
#         #             return
#         #     except Exception as e:
#         #         print("Button not found. Trying again. Attempt #" + str(attempt))
#         #     time.sleep(0.5)
#
#     def on_message(message, data):
#
#         if message['type'] == 'send':
#             print(message['payload'])
#             # if '[+] Custom dialog with multiple buttons shown successfully' == message['payload']:
#             #     trigger_button()
#         else:
#             print(message)
#
#     load_script()
#     dev.resume(pid)
#
#     sys.stdin.read()
#
#     # from manifest_parser import Parser
#     # apk_name = 'org.wordpress.android_22.7'
#     # apk_path = f'{env_vars.project_path}apks/{apk_name}.apk'
#     # m_parser = Parser(apk_path)
#     # manifest = json.loads(m_parser.parse())
#     # # for c in manifest['components']:
#     # #     if
#     # #     if len(c['intent-filters']) >
#     # print(manifest)