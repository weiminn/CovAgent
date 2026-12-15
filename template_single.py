prefix = """
console.log = function(message) { send(message); };
let currentDialog = null;
Java.perform(function () {
    const Dialog = Java.use('android.app.Dialog');
    const LinearLayout = Java.use('android.widget.LinearLayout');
    const TextView = Java.use('android.widget.TextView');
    const Button = Java.use('android.widget.Button');
    const OnClickListener = Java.use('android.view.View$OnClickListener');
    const JavaString = Java.use('java.lang.String');
    const LayoutParams = Java.use('android.widget.LinearLayout$LayoutParams');
    const ViewGroup = Java.use('android.view.ViewGroup');
    const Color = Java.use('android.graphics.Color');
    const Gravity = Java.use('android.view.Gravity');
    """

create_dialog = """
                // Create custom dialog
                const dialog = Dialog.$new(activity);
                dialog.setTitle(JavaString.$new("Frida Custom Dialog"));
                dialog.setCancelable(false);

                // Create main layout
                const mainLayout = LinearLayout.$new(activity);
                mainLayout.setOrientation(LinearLayout.VERTICAL.value);
                mainLayout.setPadding(50, 50, 50, 50);

                // Create title text
                const titleText = TextView.$new(activity);
                titleText.setText(JavaString.$new("Instrumented Transition to Unreachable Activity"));
                titleText.setTextSize(18);
                titleText.setGravity(Gravity.CENTER.value);
                titleText.setPadding(0, 0, 0, 30);
                mainLayout.addView(titleText);

                // Create message text
                const messageText = TextView.$new(activity);
                messageText.setText(JavaString.$new("This custom dialog was created with Frida."));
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
"""

def instrument_test_dialog_activity(activity_to_instrument, launch_script):
    to_instrument = prefix + '''
    const activity_to_instrument = "''' + activity_to_instrument + '''";
    Java.use(activity_to_instrument).onResume.implementation = function () {
        this.onResume(); // Call original onResume
        console.log('[+] onResume() hooked');
    
        const className = this.getClass().getName();
        console.log("[*] onResume called for: " + className);
    
        if (className !== activity_to_instrument) {
            console.log("[*] NOT showing dialog.");
            console.log("[*] Current activity: " + className);
            console.log("[*] Dialog activity: " + activity_to_instrument);
            return; // Skip other activities
        }
        console.log("[+] Showing dialog.");
    
        const activity = Java.retain(this);
    
        Java.scheduleOnMainThread(function () {
            try {
                console.log('[*] Running on main thread');
    
                if (currentDialog !== null) {
                    try {
                        currentDialog.dismiss();
                        console.log('[*] Previous dialog dismissed before showing new one.');
                    } catch (e) {
                        console.log('[*] Failed to dismiss previous dialog:', e);
                    }
                }
                ''' + create_dialog + '''
                // Button data array
                const buttonData = [
                    { text: "Unreachable Activity", action: "First button clicked", tag: "btnTestTransition" },
                ];

                // Create buttons dynamically
                buttonData.forEach(function(btnData, index) {
                    const button = Button.$new(activity);
                    button.setText(JavaString.$new(btnData.text));
                    button.setContentDescription(JavaString.$new(btnData.tag));
    
                    // Set button styling
                    const buttonParams = LayoutParams.$new(
                        LayoutParams.MATCH_PARENT.value,
                        LayoutParams.WRAP_CONTENT.value
                    );
                    buttonParams.setMargins(0, 10, 0, 10);
                    button.setLayoutParams(buttonParams);
    
                    // Create click listener for each button
                    const clickListener = Java.registerClass({
                        name: 'com.sec.android.easyMover.FridaButtonListener' + index,
                        implements: [OnClickListener],
                        methods: {
                            onClick: function (view) {
                                console.log('[+] ' + btnData.action);
    
                                // Special handling for close button
                                if (btnData.text === "Close") {
                                    dialog.dismiss();
                                } else {
                                    // Add custom logic for other buttons here
                                    console.log('[*] Button "' + btnData.text + '" pressed');
                                    
                                    ''' + launch_script + '''
                                    
                                }
                            }
                        }
                    });
    
                    button.setOnClickListener(clickListener.$new());
                    mainLayout.addView(button);
                });
    
                // Add bottom buttons to layout
                bottomLayout.addView(cancelButton);
                mainLayout.addView(bottomLayout);
    
                // Set the custom layout to dialog
                dialog.setContentView(mainLayout);
                dialog.show();
                currentDialog = dialog;
    
                console.log('[+] Custom dialog with multiple buttons shown successfully.');
            } catch (e) {
                console.error('[-] Error in UI thread:', e);
            } finally {
                activity.$dispose();  
            }
        });
    };
});
    '''
    return to_instrument